# -*- coding: utf-8 -*-
"""
TiDB Cloud 单集群双库（biobank_bacterial / biobank_viral）增量 Outbox 推送引擎。

职责边界：
- 仅执行本地折叠 Outbox 到云端 TiDB 的增量推送与 dry_run 只读预演；
- 严格遵守表推送依赖拓扑、大表小批退避、分段连接复用、独立短事务提交与原子乐观锁；
- 遇 1062 冲突自动回查甄别（同主键同指纹判为幂等成功，异主键或异指纹拦截为冲突并留档）；
- PyMySQL / certifi 与 outbox_store / row_mapper 均采用延迟导入，保证离线单测与缺驱动场景优雅降级。
"""

from __future__ import annotations

import datetime
import importlib
import importlib.util
import json
import logging
import re
import ssl
import struct
import sys
import threading
import time
import zlib
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db import conn_pool
from src.backend.services.cloud_db.schema_registry import (
    SYNC_TABLE_REGISTRY,
    TableSpec,
    get_tables_for_profile,
)
from src.backend.services.cloud_db_config_service import (
    CloudDbConfigService,
    get_cloud_db_config_service,
)

logger = logging.getLogger(__name__)

# 按 profile_id 维度的跨入口推送互斥锁（避免后台调度器与手动路由并发消费同一 Outbox 制造假冲突）
_PROFILE_PUSH_LOCKS: Dict[str, threading.Lock] = {}
_PROFILE_PUSH_LOCKS_GUARD = threading.Lock()


def _get_profile_push_lock(profile_id: str) -> threading.Lock:
    with _PROFILE_PUSH_LOCKS_GUARD:
        lock = _PROFILE_PUSH_LOCKS.get(profile_id)
        if lock is None:
            lock = threading.Lock()
            _PROFILE_PUSH_LOCKS[profile_id] = lock
        return lock

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")
_COLUMN_DEF_RE = re.compile(r"^\s*`([A-Za-z0-9_]+)`\s+(.+)$")
_GENERATED_COL_RE = re.compile(
    r"\b(?:GENERATED\s+ALWAYS\s+AS|AS\s*\(.*\)\s*(?:VIRTUAL|STORED))\b",
    re.IGNORECASE,
)

_PUSH_ORDER_BY_PROFILE: Dict[str, Tuple[str, ...]] = {
    "bacterial": (
        "bacterial_genus_rules",
        "freezers",
        "bacterial_samples",
        "sample_slot_occupancies",
        "bacterial_sequences",
        "bacterial_sample_batches",
        "preservation_batches",
        "preservation_batch_items",
        "sample_analysis_links",
        "biobank_attachments",
    ),
    "viral": (
        "viral_genus_rules",
        "freezers",
        "viral_samples",
        "sample_slot_occupancies",
        "viral_sequences",
        "viral_sample_batches",
        "matching_panels",
        "matching_plates",
        "matching_plate_wells",
        "phage_host_assays",
        "phage_assay_curves",
        "preservation_batches",
        "preservation_batch_items",
        "sample_analysis_links",
        "biobank_attachments",
    ),
}

_LARGE_PAYLOAD_TABLES: frozenset[str] = frozenset(
    {
        "bacterial_sequences",
        "viral_sequences",
        "phage_assay_curves",
        "preservation_batches",
    }
)

_SINGLE_ROW_TABLES: frozenset[str] = frozenset({"freezers"})
_BATCH_MAX_BYTES = 1_500_000
_BULK_UPDATE_CHUNK_SIZE = 50
_BULK_DELETE_CHUNK_SIZE = 80
_COMPRESS_WIRE_MIN_BYTES = 2048
_CONNECTION_ERR_CODES: frozenset[int] = frozenset({0, 2003, 2006, 2013, 2055})
_CONNECTION_ERR_CLASS_NAMES: frozenset[str] = frozenset(
    {
        "InterfaceError",
        "OperationalError",
        "_MockInterfaceError",
        "_MockOperationalError",
    }
)

_REVIVABLE_TABLES: frozenset[str] = frozenset(
    {
        "phage_host_assays",
        "sample_analysis_links",
    }
)

_SECONDARY_KEY_COL_BY_TABLE: Dict[str, str] = {
    "bacterial_samples": "active_sample_code",
    "viral_samples": "active_sample_code",
    "sample_slot_occupancies": "active_slot_key",
    "phage_host_assays": "active_external_row_key",
    "sample_analysis_links": "active_link_key",
}

_NON_FINGERPRINT_COLS: frozenset[str] = frozenset(
    {
        "sync_version",
        "created_at",
        "updated_at",
        "deleted_at",
        "active_sample_code",
        "active_slot_key",
        "active_external_row_key",
        "active_link_key",
    }
)

_SYSTEM_MANAGED_UPDATE_EXCLUDE: frozenset[str] = frozenset(
    {
        "sync_version",
        "created_at",
        "updated_at",
        "deleted_at",
    }
)


def _get_outbox_store() -> Any:
    cached = sys.modules.get("src.backend.services.cloud_db.outbox_store")
    if cached is not None:
        return cached
    return importlib.import_module("src.backend.services.cloud_db.outbox_store")


def _get_row_mapper() -> Any:
    cached = sys.modules.get("src.backend.services.cloud_db.row_mapper")
    if cached is not None:
        return cached
    return importlib.import_module("src.backend.services.cloud_db.row_mapper")


def _validate_identifier(name: str, kind: str = "标识符") -> str:
    cleaned = str(name or "").strip()
    if not _IDENTIFIER_RE.fullmatch(cleaned):
        raise ValueError(f"非法的{kind}: {name!r}")
    return cleaned


def _utc_now_str() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _extract_physical_and_generated_columns(spec: TableSpec) -> Tuple[Tuple[str, ...], Set[str]]:
    physical: List[str] = []
    generated: Set[str] = set()
    for line in spec.ddl.splitlines():
        match = _COLUMN_DEF_RE.match(line)
        if not match:
            continue
        col_name = _validate_identifier(match.group(1), "列")
        col_rest = match.group(2)
        if _GENERATED_COL_RE.search(col_rest):
            generated.add(col_name)
        else:
            physical.append(col_name)
    return tuple(physical), generated


def _build_table_columns_cache() -> Dict[Tuple[str, str], Tuple[Tuple[str, ...], Set[str]]]:
    cache: Dict[Tuple[str, str], Tuple[Tuple[str, ...], Set[str]]] = {}
    for profile_id in ("bacterial", "viral"):
        for spec in get_tables_for_profile(profile_id):
            if spec.sync_enabled:
                cache[(profile_id, spec.name)] = _extract_physical_and_generated_columns(spec)
    return cache


_TABLE_COLUMNS_CACHE: Dict[Tuple[str, str], Tuple[Tuple[str, ...], Set[str]]] = _build_table_columns_cache()


def _load_pymysql_module() -> Optional[Any]:
    cached = sys.modules.get("pymysql")
    if cached is not None:
        return cached
    try:
        if importlib.util.find_spec("pymysql") is None:
            return None
    except (ImportError, ValueError, AttributeError):
        return None
    import pymysql  # type: ignore[import-untyped]

    return pymysql


def _resolve_ca_file(custom_ca_path: str) -> Optional[str]:
    cleaned = str(custom_ca_path or "").strip()
    if cleaned:
        return cleaned
    try:
        import certifi

        return str(certifi.where())
    except Exception as exc:
        logger.debug("加载 certifi CA 证书路径失败，回退系统证书库: %s", exc)
        return None


def _build_ssl_context(ssl_mode: str, custom_ca_path: str) -> Optional[ssl.SSLContext]:
    return conn_pool.get_cached_ssl_context(ssl_mode, custom_ca_path)


def _resolve_cloud_connect_params(
    profile_id: str,
    config_service: Optional[CloudDbConfigService],
) -> Tuple[Optional[Dict[str, Any]], str, Optional[Dict[str, Any]]]:
    svc = config_service or get_cloud_db_config_service()
    effective, password = svc._resolve_effective_probe_params(profile_id, None)
    missing = [
        label
        for key, label in (("host", "主机地址"), ("database", "数据库名"), ("username", "用户名"))
        if not effective.get(key)
    ]
    if not password:
        missing.append("密码")
    if missing:
        return (
            None,
            "",
            {
                "success": False,
                "ok": False,
                "profile_id": profile_id,
                "dry_run": False,
                "error_code": "invalid_config",
                "error": f"云端数据库配置不完整，缺少: {', '.join(missing)}",
            },
        )
    try:
        effective["database"] = _validate_identifier(str(effective["database"]), "数据库")
    except ValueError as exc:
        return (
            None,
            "",
            {
                "success": False,
                "ok": False,
                "profile_id": profile_id,
                "dry_run": False,
                "error_code": "invalid_config",
                "error": str(exc),
            },
        )
    return effective, password, None


def _open_cloud_connection(
    profile_id: str,
    effective: Optional[Dict[str, Any]],
    password: str,
    pymysql_mod: Optional[Any],
    connection_factory: Optional[Callable[[], Any]],
) -> Any:
    if connection_factory is not None:
        conn = connection_factory()
        if hasattr(conn, "autocommit"):
            try:
                conn.autocommit(False)
            except Exception as exc:
                logger.debug("设置自定义连接 autocommit=False 忽略异常: %s", exc)
        return conn

    assert effective is not None and pymysql_mod is not None
    db_name = _validate_identifier(str(effective["database"]), "数据库")
    connect_kwargs: Dict[str, Any] = {
        "host": effective["host"],
        "port": int(effective["port"]),
        "user": effective["username"],
        "password": password,
        "database": db_name,
        "connect_timeout": int(effective["connect_timeout_sec"]),
        "read_timeout": max(int(effective["read_timeout_sec"]), 60),
        "write_timeout": max(int(effective["write_timeout_sec"]), 60),
        "charset": "utf8mb4",
        "autocommit": False,
        "init_command": "SET time_zone = '+00:00'",
    }
    ssl_ctx = _build_ssl_context(
        str(effective.get("ssl_mode", "verify_identity")),
        str(effective.get("ssl_ca_path", "")),
    )
    if ssl_ctx is not None:
        connect_kwargs["ssl"] = ssl_ctx

    return pymysql_mod.connect(**connect_kwargs)


def _safe_close_conn(conn: Any) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception as exc:
        logger.debug("关闭云端数据库连接异常: %s", exc)


def _safe_rollback_conn(conn: Any) -> None:
    if conn is None:
        return
    try:
        conn.rollback()
    except Exception as exc:
        logger.debug("回滚云端数据库事务异常: %s", exc)


class _SegmentedConnectionManager:
    """管理分段连接复用：达到 max_batches_per_conn 或 max_conn_seconds 主动重连。"""

    def __init__(
        self,
        *,
        profile_id: str,
        max_batches_per_conn: int,
        max_conn_seconds: int,
        effective: Optional[Dict[str, Any]],
        password: str,
        pymysql_mod: Optional[Any],
        connection_factory: Optional[Callable[[], Any]],
    ) -> None:
        self.profile_id = profile_id
        self.max_batches_per_conn = max(1, int(max_batches_per_conn))
        self.max_conn_seconds = max(1, int(max_conn_seconds))
        self.effective = effective
        self.password = password
        self.pymysql_mod = pymysql_mod
        self.connection_factory = connection_factory
        self.conn: Any = None
        self._pool_key: Optional[conn_pool.PoolKey] = None
        self.batches_on_conn = 0
        self.opened_at = 0.0
        self.reconnect_count = 0
        self.pool_reused = False

    def _open_managed_conn(self) -> Any:
        if self.connection_factory is not None:
            self._pool_key = None
            return _open_cloud_connection(
                self.profile_id,
                self.effective,
                self.password,
                self.pymysql_mod,
                self.connection_factory,
            )
        assert self.effective is not None and self.pymysql_mod is not None
        pool = conn_pool.get_cloud_db_connection_pool()
        key, conn, reused = pool.acquire(
            self.profile_id,
            self.effective,
            self.password,
            self.pymysql_mod,
            autocommit=False,
            select_database=True,
        )
        self._pool_key = key
        if reused:
            self.pool_reused = True
        return conn

    def acquire_for_batch(self) -> Any:
        if self.conn is not None:
            elapsed = time.monotonic() - self.opened_at
            if self.batches_on_conn >= self.max_batches_per_conn or elapsed >= self.max_conn_seconds:
                _safe_close_conn(self.conn)
                self.conn = None
                self._pool_key = None
                self.reconnect_count += 1

        if self.conn is None:
            self.conn = self._open_managed_conn()
            self.batches_on_conn = 0
            self.opened_at = time.monotonic()
        return self.conn

    def mark_batch_used(self) -> None:
        self.batches_on_conn += 1

    def get_existing_or_open(self) -> Any:
        if self.conn is None:
            self.conn = self._open_managed_conn()
            self.batches_on_conn = 0
            self.opened_at = time.monotonic()
        return self.conn

    def close(self) -> None:
        if self.conn is not None:
            if self._pool_key is not None and self.connection_factory is None:
                conn_pool.get_cloud_db_connection_pool().release(
                    self._pool_key, self.conn, broken=False
                )
            else:
                _safe_close_conn(self.conn)
        self.conn = None
        self._pool_key = None

    def reset_broken(self) -> None:
        if self.conn is not None:
            if self._pool_key is not None and self.connection_factory is None:
                conn_pool.get_cloud_db_connection_pool().release(
                    self._pool_key, self.conn, broken=True
                )
            else:
                _safe_close_conn(self.conn)
            self.conn = None
            self._pool_key = None
            self.reconnect_count += 1
        self.batches_on_conn = 0
        self.opened_at = 0.0


def _is_connection_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    if type(exc).__name__ in _CONNECTION_ERR_CLASS_NAMES:
        return True
    if exc.args and isinstance(exc.args[0], int) and exc.args[0] in _CONNECTION_ERR_CODES:
        return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in ("gone away", "timed out", "lost connection", "broken pipe", "connection reset")
    )


def _is_soft_deleted_item(operation: str, payload: Dict[str, Any]) -> bool:
    if str(operation or "").strip().lower() == "delete":
        return True
    deleted_at = payload.get("deleted_at")
    return deleted_at is not None and str(deleted_at).strip() != ""


def _extract_error_detail(err_info: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    if not isinstance(err_info, dict):
        return "validation_blocked", "行数据前置校验未通过"
    code = str(err_info.get("error_code") or err_info.get("code") or "validation_blocked")
    msg = str(err_info.get("message") or err_info.get("error") or err_info.get("reason") or code)
    return code, msg


def _extract_secondary_key(table_name: str, row: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    if not sec_col:
        return None, None
    if _is_soft_deleted_item("upsert", row):
        return sec_col, None
    if table_name in ("bacterial_samples", "viral_samples"):
        code = str(row.get("sample_code") or "").strip()
        return sec_col, (code or None)
    if table_name == "sample_slot_occupancies":
        box_id = str(row.get("box_id") or "").strip()
        slot_num = row.get("slot_number")
        if not box_id or slot_num is None or str(slot_num).strip() == "":
            return sec_col, None
        return sec_col, f"{box_id}#{int(slot_num):03d}"
    if table_name == "phage_host_assays":
        ext_key = str(row.get("external_row_key") or "").strip()
        return sec_col, (ext_key or None)
    if table_name == "sample_analysis_links":
        sid = str(row.get("sample_id") or "").strip()
        mod = str(row.get("module") or "").strip()
        tid = str(row.get("task_id") or "").strip()
        if sid and mod and tid:
            return sec_col, f"{sid}:{mod}:{tid}"
        return sec_col, None
    return sec_col, None


def _serialize_sql_param(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _encode_wire_param(col_name: str, value: Any, *, allow_compress: bool) -> Tuple[str, Any]:
    """对大文本/大 JSON 字段透明应用 MySQL COMPRESS/UNCOMPRESS 协议压缩，大幅降低跨境上行耗时。"""
    serialized = _serialize_sql_param(value)
    if not allow_compress or not isinstance(serialized, str):
        return "%s", serialized
    raw_bytes = serialized.encode("utf-8")
    if len(raw_bytes) < _COMPRESS_WIRE_MIN_BYTES:
        return "%s", serialized
    compressed = zlib.compress(raw_bytes, level=6)
    if len(compressed) + 4 >= int(len(raw_bytes) * 0.85):
        return "%s", serialized
    packed = struct.pack("<I", len(raw_bytes)) + compressed
    if col_name.endswith("_json"):
        return "CAST(CAST(UNCOMPRESS(%s) AS CHAR CHARACTER SET utf8mb4) AS JSON)", packed
    return "CAST(UNCOMPRESS(%s) AS CHAR CHARACTER SET utf8mb4)", packed


def _normalize_compare_value(col_name: str, value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    if col_name.endswith("_json") or isinstance(value, (dict, list)):
        parsed = value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return ""
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                return stripped
        return json.dumps(parsed, ensure_ascii=False, sort_keys=True, default=str)
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return str(value)


def _rows_business_fingerprint_match(
    profile_id: str,
    table_name: str,
    local_row: Dict[str, Any],
    remote_row: Dict[str, Any],
) -> bool:
    physical_cols, _ = _TABLE_COLUMNS_CACHE[(profile_id, table_name)]
    pk_col = str(SYNC_TABLE_REGISTRY[(profile_id, table_name)]["pk_col"])
    if str(local_row.get(pk_col) or "") != str(remote_row.get(pk_col) or ""):
        return False

    compared = 0
    for col in physical_cols:
        if col in _NON_FINGERPRINT_COLS or col == pk_col:
            continue
        if col not in local_row or col not in remote_row:
            continue
        compared += 1
        if _normalize_compare_value(col, local_row.get(col)) != _normalize_compare_value(
            col, remote_row.get(col)
        ):
            return False
    return compared > 0 or len(physical_cols) <= 5


def _is_1062_duplicate_error(exc: Exception) -> bool:
    if exc.args and exc.args[0] == 1062:
        return True
    msg = str(exc)
    return "1062" in msg or "Duplicate entry" in msg


def _is_table_missing_1146_error(exc: Exception) -> bool:
    if exc.args and exc.args[0] == 1146:
        return True
    msg = str(exc)
    return "1146" in msg or "doesn't exist" in msg


def _is_column_missing_1054_error(exc: Exception) -> bool:
    if exc.args and exc.args[0] == 1054:
        return True
    msg = str(exc)
    return "1054" in msg or "Unknown column" in msg


def _ensure_missing_schema_on_conn(
    conn: Any,
    profile_id: str,
    table_name: str,
    *,
    is_missing_table: bool,
) -> bool:
    """在推送遇 1146/1054 时仅执行幂等 CREATE TABLE IF NOT EXISTS 或补列，绝不执行 DROP。"""
    spec = next((s for s in get_tables_for_profile(profile_id) if s.name == table_name), None)
    if spec is None:
        return False
    executed = False
    with conn.cursor() as cursor:
        if is_missing_table:
            cursor.execute(spec.ddl)
            executed = True
        elif spec.column_migrations:
            for col_name, col_def in spec.column_migrations:
                try:
                    cursor.execute(f"ALTER TABLE `{table_name}` ADD COLUMN `{col_name}` {col_def}")
                    executed = True
                except Exception as col_exc:
                    if "1060" in str(col_exc) or "Duplicate column" in str(col_exc):
                        continue
                    raise
    if executed:
        conn.commit()
        logger.info("云端推送自动幂等补齐缺失结构: %s.%s", profile_id, table_name)
    return executed


def _cursor_rows_to_dicts(cursor: Any, fallback_cols: Sequence[str]) -> List[Dict[str, Any]]:
    raw_rows = cursor.fetchall() or []
    desc = getattr(cursor, "description", None)
    col_names = [str(item[0]) for item in desc] if desc else list(fallback_cols)
    results: List[Dict[str, Any]] = []
    for row in raw_rows:
        if isinstance(row, dict):
            results.append(dict(row))
        else:
            results.append({col_names[idx]: row[idx] for idx in range(min(len(col_names), len(row)))})
    return results


def _build_select_columns(profile_id: str, table_name: str) -> List[str]:
    physical_cols, _ = _TABLE_COLUMNS_CACHE[(profile_id, table_name)]
    cols: List[str] = []
    seen: Set[str] = set()
    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    candidates = list(physical_cols) + ([sec_col] if sec_col else [])
    for col in candidates:
        if col and col not in seen:
            seen.add(col)
            cols.append(col)
    return cols


def _build_prefetch_columns(profile_id: str, table_name: str) -> List[str]:
    """批前预检仅投影主键、sync_version、deleted_at 与二级唯一键，避免回拉大字段。"""
    physical_cols, _ = _TABLE_COLUMNS_CACHE[(profile_id, table_name)]
    pk_col = str(SYNC_TABLE_REGISTRY[(profile_id, table_name)]["pk_col"])
    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    candidates: List[str] = [pk_col]
    for meta_col in ("sync_version", "deleted_at"):
        if meta_col in physical_cols:
            candidates.append(meta_col)
    if sec_col:
        candidates.append(sec_col)
    cols: List[str] = []
    seen: Set[str] = set()
    for col in candidates:
        if col and col not in seen:
            seen.add(col)
            cols.append(col)
    return cols


def _prefetch_batch_remote_rows(
    cursor: Any,
    profile_id: str,
    table_name: str,
    pk_col: str,
    items: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    select_cols = _build_prefetch_columns(profile_id, table_name)
    col_sql = ", ".join(f"`{c}`" for c in select_cols)
    pk_values = list(dict.fromkeys(item["pk_val"] for item in items if item["pk_val"]))
    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    sec_values = list(dict.fromkeys(item["sec_val"] for item in items if item.get("sec_val")))

    if not pk_values and not sec_values:
        return {}, {}

    select_parts: List[str] = []
    params: List[Any] = []
    if pk_values:
        placeholders = ", ".join(["%s"] * len(pk_values))
        select_parts.append(f"SELECT {col_sql} FROM `{table_name}` WHERE `{pk_col}` IN ({placeholders})")
        params.extend(pk_values)
    if sec_col and sec_values:
        placeholders = ", ".join(["%s"] * len(sec_values))
        select_parts.append(f"SELECT {col_sql} FROM `{table_name}` WHERE `{sec_col}` IN ({placeholders})")
        params.extend(sec_values)

    sql = " UNION ".join(select_parts)
    cursor.execute(sql, tuple(params))
    rows = _cursor_rows_to_dicts(cursor, select_cols)

    remote_by_pk: Dict[str, Dict[str, Any]] = {}
    remote_by_sec: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        pk_val = str(row.get(pk_col) or "")
        if pk_val:
            remote_by_pk[pk_val] = row
        if sec_col and row.get(sec_col) is not None and row.get("deleted_at") is None:
            sec_val = str(row[sec_col])
            if sec_val:
                remote_by_sec[sec_val] = row
    return remote_by_pk, remote_by_sec


def _refetch_single_row(
    cursor: Any,
    profile_id: str,
    table_name: str,
    where_col: str,
    where_val: str,
) -> Optional[Dict[str, Any]]:
    select_cols = _build_select_columns(profile_id, table_name)
    col_sql = ", ".join(f"`{c}`" for c in select_cols)
    sql = f"SELECT {col_sql} FROM `{table_name}` WHERE `{where_col}` = %s"
    cursor.execute(sql, (where_val,))
    rows = _cursor_rows_to_dicts(cursor, select_cols)
    return rows[0] if rows else None


def _run_dry_run_preview(
    profile_id: str,
    *,
    bootstrap_snapshot: bool,
    strain_db_path: Any,
    sequences_db_path: Any,
    outbox_db_path: Any,
) -> Dict[str, Any]:
    outbox_store = _get_outbox_store()
    row_mapper = _get_row_mapper()

    folded_items = outbox_store.fold_pending_outbox(profile_id, limit=5000, db_path=outbox_db_path)
    preview_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for item in folded_items:
        tbl = str(item.get("table_name") or "")
        eid = str(item.get("entity_id") or "")
        if tbl and eid:
            preview_map[(tbl, eid)] = {
                "table_name": tbl,
                "entity_id": eid,
                "operation": str(item.get("operation") or "upsert"),
                "payload": dict(item.get("payload") or {}),
            }

    if bootstrap_snapshot:
        extracted = row_mapper.extract_local_rows_for_target(
            profile_id,
            strain_db_path=strain_db_path,
            sequences_db_path=sequences_db_path,
        )
        for tbl, rows in (extracted or {}).items():
            reg = SYNC_TABLE_REGISTRY.get((profile_id, tbl))
            if not reg:
                continue
            pk_col = str(reg["pk_col"])
            for row in rows:
                eid = str(row.get(pk_col) or "")
                if eid and (tbl, eid) not in preview_map:
                    preview_map[(tbl, eid)] = {
                        "table_name": tbl,
                        "entity_id": eid,
                        "operation": "upsert",
                        "payload": dict(row),
                    }

    planned_count = 0
    valid_count = 0
    degraded_sequences = 0
    blocked_count = 0
    blocked_previews: List[Dict[str, Any]] = []
    table_breakdown: Dict[str, Dict[str, int]] = {}

    for tbl in _PUSH_ORDER_BY_PROFILE[profile_id]:
        tbl_items = [val for (t_name, _), val in preview_map.items() if t_name == tbl]
        if not tbl_items:
            continue
        pk_col = str(SYNC_TABLE_REGISTRY[(profile_id, tbl)]["pk_col"])
        stats = {"planned": 0, "valid": 0, "blocked": 0, "degraded_sequences": 0}
        for item in tbl_items:
            planned_count += 1
            stats["planned"] += 1
            raw_row = dict(item["payload"])
            if pk_col not in raw_row or raw_row[pk_col] is None:
                raw_row[pk_col] = item["entity_id"]
            norm_row, err_info = row_mapper.validate_and_normalize_row(profile_id, tbl, raw_row)
            if norm_row is None:
                blocked_count += 1
                stats["blocked"] += 1
                err_code, err_msg = _extract_error_detail(err_info)
                blocked_previews.append(
                    {
                        "table_name": tbl,
                        "entity_id": item["entity_id"],
                        "error_code": err_code,
                        "message": err_msg,
                    }
                )
                continue
            valid_count += 1
            stats["valid"] += 1
            if row_mapper.is_sequence_degraded(raw_row, norm_row):
                degraded_sequences += 1
                stats["degraded_sequences"] += 1
        table_breakdown[tbl] = stats

    return {
        "success": True,
        "ok": True,
        "profile_id": profile_id,
        "dry_run": True,
        "planned_count": planned_count,
        "valid_count": valid_count,
        "degraded_sequences": degraded_sequences,
        "blocked_count": blocked_count,
        "blocked_previews": blocked_previews,
        "table_breakdown": table_breakdown,
    }


def _record_conflict_and_collect(
    *,
    outbox_store: Any,
    outbox_db_path: Any,
    profile_id: str,
    table_name: str,
    entity_id: str,
    change_ids: List[str],
    conflict_type: str,
    message: str,
    local_sync_version: Optional[int],
    remote_sync_version: Optional[int],
    local_summary: Optional[Dict[str, Any]],
    remote_summary: Optional[Dict[str, Any]],
    conflicts_out: List[Dict[str, Any]],
) -> None:
    conflict_id = outbox_store.record_conflict(
        db_target=profile_id,
        table_name=table_name,
        entity_id=entity_id,
        conflict_type=conflict_type,
        message=message,
        local_sync_version=local_sync_version,
        remote_sync_version=remote_sync_version,
        local_summary=local_summary,
        remote_summary=remote_summary,
        db_path=outbox_db_path,
    )
    outbox_store.mark_outbox_items(
        change_ids,
        "conflict",
        error_code=conflict_type,
        error_message=message,
        db_path=outbox_db_path,
    )
    conflicts_out.append(
        {
            "conflict_id": conflict_id,
            "table_name": table_name,
            "entity_id": entity_id,
            "conflict_type": conflict_type,
            "message": message,
        }
    )


def _handle_soft_delete_row(
    cursor: Any,
    item: Dict[str, Any],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    pk_val = item["pk_val"]
    remote_row = remote_by_pk.get(pk_val)
    if remote_row is None:
        return "idempotent", None

    norm_row = item["norm_row"]
    expected_ver = item["expected_ver"]
    deleted_at_val = _serialize_sql_param(norm_row.get("deleted_at"))
    sql = (
        f"UPDATE `{table_name}` "
        "SET `deleted_at` = COALESCE(%s, CURRENT_TIMESTAMP(3)), "
        "`sync_version` = `sync_version` + 1, "
        "`updated_at` = CURRENT_TIMESTAMP(3) "
        f"WHERE `{pk_col}` = %s AND `sync_version` = %s"
    )
    cursor.execute(sql, (deleted_at_val, pk_val, expected_ver))
    if cursor.rowcount != 1:
        return "conflict", {
            "conflict_type": "version_conflict",
            "message": f"{table_name}.{pk_val} 软删并发版本冲突（期望 sync_version={expected_ver}）",
            "local_sync_version": expected_ver,
            "remote_sync_version": remote_row.get("sync_version"),
            "local_summary": {pk_col: pk_val, "operation": "delete"},
            "remote_summary": {pk_col: pk_val, "sync_version": remote_row.get("sync_version")},
        }

    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    if sec_col and remote_row.get(sec_col) is not None:
        remote_by_sec.pop(str(remote_row[sec_col]), None)
    updated_remote = dict(remote_row)
    updated_remote["deleted_at"] = deleted_at_val or _utc_now_str()
    updated_remote["sync_version"] = int(remote_row.get("sync_version") or expected_ver) + 1
    if sec_col:
        updated_remote[sec_col] = None
    remote_by_pk[pk_val] = updated_remote
    return "pushed", None


def _execute_update_existing(
    cursor: Any,
    item: Dict[str, Any],
    remote_row: Dict[str, Any],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    is_revive: bool,
    allow_compress: bool = False,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    pk_val = item["pk_val"]
    norm_row = item["norm_row"]
    physical_cols, _ = _TABLE_COLUMNS_CACHE[(profile_id, table_name)]
    update_cols = [
        col
        for col in physical_cols
        if col != pk_col and col not in _SYSTEM_MANAGED_UPDATE_EXCLUDE and col in norm_row
    ]

    set_clauses: List[str] = []
    params: List[Any] = []
    for col in update_cols:
        expr, param_val = _encode_wire_param(col, norm_row[col], allow_compress=allow_compress)
        set_clauses.append(f"`{col}` = {expr}")
        params.append(param_val)
    if is_revive:
        set_clauses.append("`deleted_at` = NULL")
    set_clauses.append("`sync_version` = `sync_version` + 1")
    set_clauses.append("`updated_at` = CURRENT_TIMESTAMP(3)")

    expected_ver = int(remote_row["sync_version"]) if is_revive else item["expected_ver"]
    sql = (
        f"UPDATE `{table_name}` "
        f"SET {', '.join(set_clauses)} "
        f"WHERE `{pk_col}` = %s AND `sync_version` = %s"
    )
    params.extend([pk_val, expected_ver])
    cursor.execute(sql, tuple(params))

    if cursor.rowcount != 1:
        return "conflict", {
            "conflict_type": "version_conflict",
            "message": f"{table_name}.{pk_val} 更新乐观锁校验失败（期望 sync_version={expected_ver}）",
            "local_sync_version": item["expected_ver"],
            "remote_sync_version": remote_row.get("sync_version"),
            "local_summary": {pk_col: pk_val, "sync_version": item["expected_ver"]},
            "remote_summary": {pk_col: pk_val, "sync_version": remote_row.get("sync_version")},
        }

    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    if sec_col and remote_row.get(sec_col) is not None:
        remote_by_sec.pop(str(remote_row[sec_col]), None)
    new_remote = dict(remote_row)
    for col in update_cols:
        new_remote[col] = norm_row[col]
    if is_revive:
        new_remote["deleted_at"] = None
    new_remote["sync_version"] = int(remote_row.get("sync_version") or expected_ver) + 1
    if sec_col and item.get("sec_val"):
        new_remote[sec_col] = item["sec_val"]
        remote_by_sec[item["sec_val"]] = new_remote
    remote_by_pk[pk_val] = new_remote
    return "pushed", None


def _handle_existing_remote_row(
    cursor: Any,
    item: Dict[str, Any],
    remote_row: Dict[str, Any],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    allow_compress: bool = False,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    pk_val = item["pk_val"]
    remote_deleted = remote_row.get("deleted_at") is not None
    is_revive = (table_name in _REVIVABLE_TABLES) and remote_deleted
    remote_ver = int(remote_row.get("sync_version") or 1)
    expected_ver = item["expected_ver"]

    if not is_revive and (expected_ver != remote_ver or remote_deleted):
        return "conflict", {
            "conflict_type": "version_conflict",
            "message": (
                f"{table_name}.{pk_val} 版本冲突：本地基线 sync_version={expected_ver}，"
                f"云端 sync_version={remote_ver}"
            ),
            "local_sync_version": expected_ver,
            "remote_sync_version": remote_ver,
            "local_summary": {pk_col: pk_val, "sync_version": expected_ver},
            "remote_summary": {
                pk_col: pk_val,
                "sync_version": remote_ver,
                "deleted_at": remote_row.get("deleted_at"),
            },
        }

    return _execute_update_existing(
        cursor,
        item,
        remote_row,
        remote_by_pk,
        remote_by_sec,
        profile_id=profile_id,
        table_name=table_name,
        pk_col=pk_col,
        is_revive=is_revive,
        allow_compress=allow_compress,
    )


def _handle_insert_duplicate_1062(
    cursor: Any,
    item: Dict[str, Any],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    pk_val = item["pk_val"]
    norm_row = item["norm_row"]
    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    sec_val = item.get("sec_val")

    refetched_pk = _refetch_single_row(cursor, profile_id, table_name, pk_col, pk_val)
    if refetched_pk is not None:
        remote_by_pk[pk_val] = refetched_pk
        if sec_col and refetched_pk.get(sec_col) is not None and refetched_pk.get("deleted_at") is None:
            remote_by_sec[str(refetched_pk[sec_col])] = refetched_pk
        if _rows_business_fingerprint_match(profile_id, table_name, norm_row, refetched_pk):
            return "idempotent", None
        return "conflict", {
            "conflict_type": "version_conflict",
            "message": f"{table_name}.{pk_val} 主键 1062 冲突且业务指纹不一致",
            "local_sync_version": item["expected_ver"],
            "remote_sync_version": refetched_pk.get("sync_version"),
            "local_summary": {pk_col: pk_val, "sec_val": sec_val},
            "remote_summary": {pk_col: pk_val, "sync_version": refetched_pk.get("sync_version")},
        }

    refetched_sec = (
        _refetch_single_row(cursor, profile_id, table_name, sec_col, sec_val)
        if (sec_col and sec_val)
        else None
    )
    remote_pk = str(refetched_sec.get(pk_col) or "") if refetched_sec else ""
    if refetched_sec is not None and sec_col and sec_val:
        remote_by_sec[sec_val] = refetched_sec
    return "conflict", {
        "conflict_type": "unique_key_conflict",
        "message": f"{table_name}.{pk_val} 唯一业务键 {sec_val or ''} 已被云端记录 {remote_pk or 'unknown'} 占用",
        "local_sync_version": item["expected_ver"],
        "remote_sync_version": refetched_sec.get("sync_version") if refetched_sec else None,
        "local_summary": {pk_col: pk_val, "sec_key": sec_val},
        "remote_summary": {pk_col: remote_pk, "sec_key": sec_val},
    }


def _cache_inserted_row(
    item: Dict[str, Any],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    table_name: str,
) -> None:
    norm_row = item["norm_row"]
    pk_val = item["pk_val"]
    stored = dict(norm_row)
    stored.setdefault("sync_version", max(1, int(norm_row.get("sync_version") or 1)))
    stored.setdefault("deleted_at", None)
    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    if sec_col and item.get("sec_val"):
        stored[sec_col] = item["sec_val"]
        remote_by_sec[item["sec_val"]] = stored
    remote_by_pk[pk_val] = stored


def _execute_bulk_insert_rows(
    cursor: Any,
    items: Sequence[Dict[str, Any]],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    allow_compress: bool = False,
) -> Tuple[List[str], int, List[Tuple[Dict[str, Any], Dict[str, Any]]]]:
    """纯新增行合并单条多行 INSERT，若遇 1062 并发撞键则回退逐行甄别。"""
    physical_cols, _ = _TABLE_COLUMNS_CACHE[(profile_id, table_name)]
    present_cols: Set[str] = set()
    for item in items:
        present_cols.update(item["norm_row"].keys())

    data_cols = [
        col
        for col in physical_cols
        if col not in ("created_at", "updated_at")
        and (col == "sync_version" or col in present_cols)
    ]
    insert_cols_sql = ", ".join([f"`{c}`" for c in data_cols] + ["`created_at`", "`updated_at`"])
    row_sql_parts: List[str] = []
    params: List[Any] = []
    for item in items:
        norm_row = item["norm_row"]
        col_exprs: List[str] = []
        for col in data_cols:
            if col == "sync_version":
                col_exprs.append("%s")
                params.append(max(1, int(norm_row.get("sync_version") or 1)))
            else:
                expr, pval = _encode_wire_param(col, norm_row.get(col), allow_compress=allow_compress)
                col_exprs.append(expr)
                params.append(pval)
        col_exprs.extend(["CURRENT_TIMESTAMP(3)", "CURRENT_TIMESTAMP(3)"])
        row_sql_parts.append(f"({', '.join(col_exprs)})")
    values_sql = ", ".join(row_sql_parts)
    sql = f"INSERT INTO `{table_name}` ({insert_cols_sql}) VALUES {values_sql}"

    try:
        cursor.execute(sql, tuple(params))
        pushed_ids: List[str] = []
        for item in items:
            _cache_inserted_row(item, remote_by_pk, remote_by_sec, table_name=table_name)
            pushed_ids.extend(item["change_ids"])
        return pushed_ids, 0, []
    except Exception as exc:
        if not _is_1062_duplicate_error(exc):
            raise

    pushed_ids = []
    idempotent_count = 0
    conflicts: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for item in items:
        outcome, conflict_payload = _process_single_row(
            cursor,
            item,
            remote_by_pk,
            remote_by_sec,
            profile_id=profile_id,
            table_name=table_name,
            pk_col=pk_col,
        )
        if outcome == "conflict" and conflict_payload is not None:
            conflicts.append((item, conflict_payload))
        else:
            pushed_ids.extend(item["change_ids"])
            if outcome == "idempotent":
                idempotent_count += 1
    return pushed_ids, idempotent_count, conflicts


def _split_sequential_and_bulk_items(
    items: Sequence[Dict[str, Any]],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    pk_col: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """划分顺序处理项（删除/更新/撞键）与无冲突纯新增候选项。"""
    seq_items: List[Dict[str, Any]] = []
    bulk_items: List[Dict[str, Any]] = []
    seen_secs: Set[str] = set()

    for item in items:
        pk_val = item["pk_val"]
        sec_val = item.get("sec_val")
        sec_conflict = remote_by_sec.get(sec_val) if sec_val else None
        has_sec_conflict = bool(
            sec_conflict is not None
            and str(sec_conflict.get(pk_col) or "") != pk_val
            and sec_conflict.get("deleted_at") is None
        )
        is_existing = pk_val in remote_by_pk
        is_dup_sec = bool(sec_val and sec_val in seen_secs)
        if item["is_delete"] or is_existing or has_sec_conflict or is_dup_sec:
            seq_items.append(item)
            continue
        if sec_val:
            seen_secs.add(sec_val)
        bulk_items.append(item)

    if len(bulk_items) < 2:
        return list(items), []
    return seq_items, bulk_items


def _handle_insert_row(
    cursor: Any,
    item: Dict[str, Any],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    allow_compress: bool = False,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    norm_row = item["norm_row"]
    physical_cols, _ = _TABLE_COLUMNS_CACHE[(profile_id, table_name)]

    insert_cols: List[str] = []
    placeholders: List[str] = []
    params: List[Any] = []
    for col in physical_cols:
        if col in ("created_at", "updated_at"):
            continue
        if col == "sync_version":
            insert_cols.append("`sync_version`")
            placeholders.append("%s")
            params.append(max(1, int(norm_row.get("sync_version") or 1)))
            continue
        if col in norm_row:
            insert_cols.append(f"`{col}`")
            expr, pval = _encode_wire_param(col, norm_row[col], allow_compress=allow_compress)
            placeholders.append(expr)
            params.append(pval)

    insert_cols.extend(["`created_at`", "`updated_at`"])
    placeholders.extend(["CURRENT_TIMESTAMP(3)", "CURRENT_TIMESTAMP(3)"])

    sql = f"INSERT INTO `{table_name}` ({', '.join(insert_cols)}) VALUES ({', '.join(placeholders)})"
    try:
        cursor.execute(sql, tuple(params))
    except Exception as exc:
        if not _is_1062_duplicate_error(exc):
            raise
        return _handle_insert_duplicate_1062(
            cursor,
            item,
            remote_by_pk,
            remote_by_sec,
            profile_id=profile_id,
            table_name=table_name,
            pk_col=pk_col,
        )

    _cache_inserted_row(item, remote_by_pk, remote_by_sec, table_name=table_name)
    return "pushed", None


def _process_single_row(
    cursor: Any,
    item: Dict[str, Any],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    allow_compress: bool = False,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    if item["is_delete"]:
        return _handle_soft_delete_row(
            cursor,
            item,
            remote_by_pk,
            remote_by_sec,
            profile_id=profile_id,
            table_name=table_name,
            pk_col=pk_col,
        )

    sec_val = item.get("sec_val")
    pk_val = item["pk_val"]
    if sec_val:
        sec_conflict = remote_by_sec.get(sec_val)
        if (
            sec_conflict is not None
            and str(sec_conflict.get(pk_col) or "") != pk_val
            and sec_conflict.get("deleted_at") is None
        ):
            remote_pk = str(sec_conflict.get(pk_col) or "")
            return "conflict", {
                "conflict_type": "unique_key_conflict",
                "message": f"{table_name}.{pk_val} 唯一业务键 {sec_val} 与云端在库记录 {remote_pk} 冲突",
                "local_sync_version": item["expected_ver"],
                "remote_sync_version": sec_conflict.get("sync_version"),
                "local_summary": {pk_col: pk_val, "sec_key": sec_val},
                "remote_summary": {pk_col: remote_pk, "sec_key": sec_val},
            }

    remote_row = remote_by_pk.get(pk_val)
    if remote_row is not None:
        return _handle_existing_remote_row(
            cursor,
            item,
            remote_row,
            remote_by_pk,
            remote_by_sec,
            profile_id=profile_id,
            table_name=table_name,
            pk_col=pk_col,
            allow_compress=allow_compress,
        )

    return _handle_insert_row(
        cursor,
        item,
        remote_by_pk,
        remote_by_sec,
        profile_id=profile_id,
        table_name=table_name,
        pk_col=pk_col,
        allow_compress=allow_compress,
    )


def _prepare_batch_items(
    raw_batch: Sequence[Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    row_mapper: Any,
    outbox_store: Any,
    outbox_db_path: Any,
    conflicts_out: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], int, int]:
    prepared: List[Dict[str, Any]] = []
    degraded_count = 0
    conflict_count = 0

    for raw_item in raw_batch:
        entity_id = str(raw_item.get("entity_id") or "")
        change_ids = [str(cid) for cid in (raw_item.get("change_ids") or [])]
        raw_payload = dict(raw_item.get("payload") or {})
        if pk_col not in raw_payload or raw_payload[pk_col] is None:
            raw_payload[pk_col] = entity_id

        norm_row, err_info = row_mapper.validate_and_normalize_row(profile_id, table_name, raw_payload)
        if norm_row is None:
            err_code, err_msg = _extract_error_detail(err_info)
            conflict_count += 1
            _record_conflict_and_collect(
                outbox_store=outbox_store,
                outbox_db_path=outbox_db_path,
                profile_id=profile_id,
                table_name=table_name,
                entity_id=entity_id,
                change_ids=change_ids,
                conflict_type=err_code,
                message=err_msg,
                local_sync_version=raw_item.get("base_sync_version"),
                remote_sync_version=None,
                local_summary={pk_col: entity_id},
                remote_summary=None,
                conflicts_out=conflicts_out,
            )
            continue

        if row_mapper.is_sequence_degraded(raw_payload, norm_row):
            degraded_count += 1

        operation = str(raw_item.get("operation") or "upsert").strip().lower()
        is_delete = _is_soft_deleted_item(operation, norm_row)
        base_ver = raw_item.get("base_sync_version")
        expected_ver = int(base_ver) if base_ver is not None else int(norm_row.get("sync_version") or 1)
        _, sec_val = _extract_secondary_key(table_name, norm_row)
        prepared.append(
            {
                "entity_id": entity_id,
                "pk_val": str(norm_row.get(pk_col) or entity_id),
                "change_ids": change_ids,
                "payload_hash": str(raw_item.get("payload_hash") or ""),
                "norm_row": norm_row,
                "is_delete": is_delete,
                "expected_ver": expected_ver,
                "sec_val": None if is_delete else sec_val,
            }
        )

    # 软删排在同批新增/更新之前，支持同批释放唯一键后立即复用（T06）
    prepared.sort(key=lambda entry: 0 if entry["is_delete"] else 1)
    return prepared, degraded_count, conflict_count


def _fallback_process_rows(
    cursor: Any,
    items: Sequence[Dict[str, Any]],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    allow_compress: bool = False,
) -> Tuple[List[str], int, int, List[Tuple[Dict[str, Any], Dict[str, Any]]]]:
    pushed_ids: List[str] = []
    pushed_count = 0
    idempotent_count = 0
    conflicts: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for item in items:
        outcome, conflict_payload = _process_single_row(
            cursor,
            item,
            remote_by_pk,
            remote_by_sec,
            profile_id=profile_id,
            table_name=table_name,
            pk_col=pk_col,
            allow_compress=allow_compress,
        )
        if outcome == "conflict" and conflict_payload is not None:
            conflicts.append((item, conflict_payload))
        else:
            pushed_ids.extend(item["change_ids"])
            pushed_count += 1
            if outcome == "idempotent":
                idempotent_count += 1
    return pushed_ids, pushed_count, idempotent_count, conflicts


def _execute_bulk_soft_delete_rows(
    cursor: Any,
    items: Sequence[Dict[str, Any]],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    allow_compress: bool = False,
) -> Tuple[List[str], int, int, List[Tuple[Dict[str, Any], Dict[str, Any]]]]:
    """同批多条无冲突软删合并为单条批量 UPDATE，遇并发版本不符时回滚 SAVEPOINT 并回退逐行。"""
    pushed_ids: List[str] = []
    pushed_count = 0
    idempotent_count = 0
    conflicts: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    bulk_candidates: List[Dict[str, Any]] = []
    fallback_items: List[Dict[str, Any]] = []

    for item in items:
        pk_val = item["pk_val"]
        remote_row = remote_by_pk.get(pk_val)
        if remote_row is None:
            pushed_ids.extend(item["change_ids"])
            pushed_count += 1
            idempotent_count += 1
            continue
        remote_ver = int(remote_row.get("sync_version") or 1)
        if item["expected_ver"] != remote_ver:
            fallback_items.append(item)
            continue
        bulk_candidates.append(item)

    if len(bulk_candidates) < 2:
        fallback_items.extend(bulk_candidates)
        bulk_candidates = []

    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    for start in range(0, len(bulk_candidates), _BULK_DELETE_CHUNK_SIZE):
        chunk = bulk_candidates[start : start + _BULK_DELETE_CHUNK_SIZE]
        case_parts: List[str] = []
        where_parts: List[str] = []
        params: List[Any] = []
        for item in chunk:
            pk_val = item["pk_val"]
            deleted_at_val = _serialize_sql_param(item["norm_row"].get("deleted_at"))
            case_parts.append("WHEN %s THEN COALESCE(%s, CURRENT_TIMESTAMP(3))")
            params.extend([pk_val, deleted_at_val])
        for item in chunk:
            where_parts.append(f"(`{pk_col}` = %s AND `sync_version` = %s)")
            params.extend([item["pk_val"], item["expected_ver"]])

        sql = (
            f"UPDATE `{table_name}` "
            f"SET `deleted_at` = CASE `{pk_col}` {' '.join(case_parts)} END, "
            "`sync_version` = `sync_version` + 1, "
            "`updated_at` = CURRENT_TIMESTAMP(3) "
            f"WHERE {' OR '.join(where_parts)}"
        )
        cursor.execute("SAVEPOINT sp_bulk_del")
        try:
            cursor.execute(sql, tuple(params))
            if cursor.rowcount == len(chunk):
                cursor.execute("RELEASE SAVEPOINT sp_bulk_del")
                now_str = _utc_now_str()
                for item in chunk:
                    pk_val = item["pk_val"]
                    remote_row = remote_by_pk[pk_val]
                    if sec_col and remote_row.get(sec_col) is not None:
                        remote_by_sec.pop(str(remote_row[sec_col]), None)
                    updated_remote = dict(remote_row)
                    updated_remote["deleted_at"] = _serialize_sql_param(item["norm_row"].get("deleted_at")) or now_str
                    updated_remote["sync_version"] = int(remote_row.get("sync_version") or item["expected_ver"]) + 1
                    if sec_col:
                        updated_remote[sec_col] = None
                    remote_by_pk[pk_val] = updated_remote
                    pushed_ids.extend(item["change_ids"])
                    pushed_count += 1
                continue
        except Exception as exc:
            if not _is_1062_duplicate_error(exc):
                cursor.execute("ROLLBACK TO SAVEPOINT sp_bulk_del")
                cursor.execute("RELEASE SAVEPOINT sp_bulk_del")
                raise
        cursor.execute("ROLLBACK TO SAVEPOINT sp_bulk_del")
        cursor.execute("RELEASE SAVEPOINT sp_bulk_del")
        fallback_items.extend(chunk)

    if fallback_items:
        f_ids, f_push, f_idem, f_cnfs = _fallback_process_rows(
            cursor, fallback_items, remote_by_pk, remote_by_sec,
            profile_id=profile_id, table_name=table_name, pk_col=pk_col,
            allow_compress=allow_compress,
        )
        pushed_ids.extend(f_ids)
        pushed_count += f_push
        idempotent_count += f_idem
        conflicts.extend(f_cnfs)

    return pushed_ids, pushed_count, idempotent_count, conflicts


def _execute_bulk_update_rows(
    cursor: Any,
    items: Sequence[Dict[str, Any]],
    remote_by_pk: Dict[str, Dict[str, Any]],
    remote_by_sec: Dict[str, Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    allow_compress: bool = False,
) -> Tuple[List[str], int, int, List[Tuple[Dict[str, Any], Dict[str, Any]]]]:
    """同批多条常规更新合并为单条 CASE WHEN UPDATE，并发或唯一键冲突时回滚 SAVEPOINT 并回退逐行。"""
    physical_cols, _ = _TABLE_COLUMNS_CACHE[(profile_id, table_name)]
    sec_col = _SECONDARY_KEY_COL_BY_TABLE.get(table_name)
    groups: Dict[Tuple[str, ...], List[Dict[str, Any]]] = {}
    fallback_items: List[Dict[str, Any]] = []
    seen_secs: Set[str] = set()

    for item in items:
        pk_val = item["pk_val"]
        remote_row = remote_by_pk.get(pk_val)
        if remote_row is None:
            fallback_items.append(item)
            continue
        remote_deleted = remote_row.get("deleted_at") is not None
        remote_ver = int(remote_row.get("sync_version") or 1)
        sec_val = item.get("sec_val")
        sec_conflict = remote_by_sec.get(sec_val) if sec_val else None
        has_sec_conflict = bool(
            sec_conflict is not None
            and str(sec_conflict.get(pk_col) or "") != pk_val
            and sec_conflict.get("deleted_at") is None
        )
        is_dup_sec = bool(sec_val and sec_val in seen_secs)
        if remote_deleted or item["expected_ver"] != remote_ver or has_sec_conflict or is_dup_sec:
            fallback_items.append(item)
            continue
        update_cols = tuple(
            col
            for col in physical_cols
            if col != pk_col and col not in _SYSTEM_MANAGED_UPDATE_EXCLUDE and col in item["norm_row"]
        )
        if not update_cols:
            fallback_items.append(item)
            continue
        if sec_val:
            seen_secs.add(sec_val)
        groups.setdefault(update_cols, []).append(item)

    pushed_ids: List[str] = []
    pushed_count = 0
    idempotent_count = 0
    conflicts: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []

    for update_cols, group_items in groups.items():
        if len(group_items) < 2:
            fallback_items.extend(group_items)
            continue
        for start in range(0, len(group_items), _BULK_UPDATE_CHUNK_SIZE):
            chunk = group_items[start : start + _BULK_UPDATE_CHUNK_SIZE]
            set_clauses: List[str] = []
            params: List[Any] = []
            for col in update_cols:
                when_parts: List[str] = []
                for item in chunk:
                    expr, pval = _encode_wire_param(col, item["norm_row"][col], allow_compress=allow_compress)
                    when_parts.append(f"WHEN %s THEN {expr}")
                    params.extend([item["pk_val"], pval])
                set_clauses.append(f"`{col}` = CASE `{pk_col}` {' '.join(when_parts)} END")
            set_clauses.append("`sync_version` = `sync_version` + 1")
            set_clauses.append("`updated_at` = CURRENT_TIMESTAMP(3)")

            where_parts: List[str] = []
            for item in chunk:
                where_parts.append(f"(`{pk_col}` = %s AND `sync_version` = %s)")
                params.extend([item["pk_val"], item["expected_ver"]])

            sql = (
                f"UPDATE `{table_name}` "
                f"SET {', '.join(set_clauses)} "
                f"WHERE {' OR '.join(where_parts)}"
            )
            cursor.execute("SAVEPOINT sp_bulk_upd")
            try:
                cursor.execute(sql, tuple(params))
                if cursor.rowcount == len(chunk):
                    cursor.execute("RELEASE SAVEPOINT sp_bulk_upd")
                    for item in chunk:
                        pk_val = item["pk_val"]
                        remote_row = remote_by_pk[pk_val]
                        if sec_col and remote_row.get(sec_col) is not None:
                            remote_by_sec.pop(str(remote_row[sec_col]), None)
                        new_remote = dict(remote_row)
                        for col in update_cols:
                            new_remote[col] = item["norm_row"][col]
                        new_remote["sync_version"] = int(remote_row.get("sync_version") or item["expected_ver"]) + 1
                        if sec_col and item.get("sec_val"):
                            new_remote[sec_col] = item["sec_val"]
                            remote_by_sec[item["sec_val"]] = new_remote
                        remote_by_pk[pk_val] = new_remote
                        pushed_ids.extend(item["change_ids"])
                        pushed_count += 1
                    continue
            except Exception as exc:
                if not _is_1062_duplicate_error(exc):
                    cursor.execute("ROLLBACK TO SAVEPOINT sp_bulk_upd")
                    cursor.execute("RELEASE SAVEPOINT sp_bulk_upd")
                    raise
            cursor.execute("ROLLBACK TO SAVEPOINT sp_bulk_upd")
            cursor.execute("RELEASE SAVEPOINT sp_bulk_upd")
            fallback_items.extend(chunk)

    if fallback_items:
        f_ids, f_push, f_idem, f_cnfs = _fallback_process_rows(
            cursor, fallback_items, remote_by_pk, remote_by_sec,
            profile_id=profile_id, table_name=table_name, pk_col=pk_col,
            allow_compress=allow_compress,
        )
        pushed_ids.extend(f_ids)
        pushed_count += f_push
        idempotent_count += f_idem
        conflicts.extend(f_cnfs)

    return pushed_ids, pushed_count, idempotent_count, conflicts


def _run_batch_sql_phase(
    cursor: Any,
    prepared: Sequence[Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    allow_compress: bool = False,
) -> Tuple[List[str], int, int, List[Tuple[Dict[str, Any], Dict[str, Any]]], List[Dict[str, Any]]]:
    remote_by_pk, remote_by_sec = _prefetch_batch_remote_rows(
        cursor, profile_id, table_name, pk_col, prepared
    )
    delete_items: List[Dict[str, Any]] = []
    update_items: List[Dict[str, Any]] = []
    sec_conflict_items: List[Dict[str, Any]] = []
    deferred_inserts: List[Dict[str, Any]] = []

    for item in prepared:
        if item["is_delete"]:
            delete_items.append(item)
            continue
        pk_val = item["pk_val"]
        if pk_val in remote_by_pk:
            update_items.append(item)
            continue
        sec_val = item.get("sec_val")
        sec_conflict = remote_by_sec.get(sec_val) if sec_val else None
        has_sec_conflict = bool(
            sec_conflict is not None
            and str(sec_conflict.get(pk_col) or "") != pk_val
            and sec_conflict.get("deleted_at") is None
        )
        if has_sec_conflict:
            sec_conflict_items.append(item)
        else:
            deferred_inserts.append(item)

    pushed_ids: List[str] = []
    pushed_count = 0
    idempotent_count = 0
    conflicts: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []

    # 1. 先执行同批软删（释放唯一键供后续同批新增/更新复用 T06）
    if delete_items:
        d_ids, d_push, d_idem, d_cnfs = _execute_bulk_soft_delete_rows(
            cursor, delete_items, remote_by_pk, remote_by_sec,
            profile_id=profile_id, table_name=table_name, pk_col=pk_col,
        )
        pushed_ids.extend(d_ids)
        pushed_count += d_push
        idempotent_count += d_idem
        conflicts.extend(d_cnfs)

    # 2. 执行已存在行更新（合并为单条 CASE WHEN UPDATE）
    if update_items:
        u_ids, u_push, u_idem, u_cnfs = _execute_bulk_update_rows(
            cursor, update_items, remote_by_pk, remote_by_sec,
            profile_id=profile_id, table_name=table_name, pk_col=pk_col,
            allow_compress=allow_compress,
        )
        pushed_ids.extend(u_ids)
        pushed_count += u_push
        idempotent_count += u_idem
        conflicts.extend(u_cnfs)

    # 3. 处理潜在二级键冲突项（可能在步骤 1 软删后已解除冲突）
    if sec_conflict_items:
        s_ids, s_push, s_idem, s_cnfs = _fallback_process_rows(
            cursor, sec_conflict_items, remote_by_pk, remote_by_sec,
            profile_id=profile_id, table_name=table_name, pk_col=pk_col,
            allow_compress=allow_compress,
        )
        pushed_ids.extend(s_ids)
        pushed_count += s_push
        idempotent_count += s_idem
        conflicts.extend(s_cnfs)

    # 4. 纯新增行批量 INSERT
    post_seq, bulk_items = _split_sequential_and_bulk_items(
        deferred_inserts, remote_by_pk, remote_by_sec, pk_col=pk_col
    )
    if bulk_items:
        blk_ids, blk_idem, blk_cnfs = _execute_bulk_insert_rows(
            cursor, bulk_items, remote_by_pk, remote_by_sec,
            profile_id=profile_id, table_name=table_name, pk_col=pk_col,
            allow_compress=allow_compress,
        )
        pushed_ids.extend(blk_ids)
        pushed_count += len(bulk_items) - len(blk_cnfs)
        idempotent_count += blk_idem
        conflicts.extend(blk_cnfs)

    if post_seq:
        p_ids, p_push, p_idem, p_cnfs = _fallback_process_rows(
            cursor, post_seq, remote_by_pk, remote_by_sec,
            profile_id=profile_id, table_name=table_name, pk_col=pk_col,
            allow_compress=allow_compress,
        )
        pushed_ids.extend(p_ids)
        pushed_count += p_push
        idempotent_count += p_idem
        conflicts.extend(p_cnfs)

    pushed_id_set = set(pushed_ids)
    conflict_entity_ids = {str(item["entity_id"]) for item, _ in conflicts}
    now_iso = _utc_now_str()
    synced_versions: List[Dict[str, Any]] = []
    for item in prepared:
        eid = str(item["entity_id"])
        if eid in conflict_entity_ids:
            continue
        if not any(cid in pushed_id_set for cid in item["change_ids"]):
            continue
        remote_row = remote_by_pk.get(item["pk_val"])
        if remote_row is not None:
            remote_ver = max(1, int(remote_row.get("sync_version") or item["expected_ver"] or 1))
            is_del = remote_row.get("deleted_at") is not None
        else:
            remote_ver = max(1, int(item["expected_ver"] or 1))
            is_del = bool(item["is_delete"])
        synced_versions.append(
            {
                "entity_id": eid,
                "remote_sync_version": remote_ver,
                "remote_updated_at": now_iso,
                "payload_hash": str(item.get("payload_hash") or ""),
                "is_deleted": is_del,
            }
        )

    return pushed_ids, pushed_count, idempotent_count, conflicts, synced_versions


def _persist_batch_results(
    *,
    pushed_ids: Sequence[str],
    conflicts: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    synced_versions: Sequence[Dict[str, Any]],
    profile_id: str,
    table_name: str,
    outbox_store: Any,
    outbox_db_path: Any,
    conflicts_out: List[Dict[str, Any]],
) -> None:
    if pushed_ids:
        outbox_store.mark_outbox_items(list(pushed_ids), "pushed", db_path=outbox_db_path)
    if synced_versions:
        upsert_fn = getattr(outbox_store, "upsert_entity_versions_batch", None)
        if callable(upsert_fn):
            try:
                upsert_fn(
                    profile_id,
                    table_name,
                    list(synced_versions),
                    db_path=outbox_db_path,
                )
            except Exception as exc:
                logger.warning(
                    "回写本地实体 sync_version 基线失败 (%s.%s): %s",
                    profile_id,
                    table_name,
                    exc,
                )
    for item, cnf in conflicts:
        _record_conflict_and_collect(
            outbox_store=outbox_store,
            outbox_db_path=outbox_db_path,
            profile_id=profile_id,
            table_name=table_name,
            entity_id=item["entity_id"],
            change_ids=item["change_ids"],
            conflict_type=cnf["conflict_type"],
            message=cnf["message"],
            local_sync_version=cnf.get("local_sync_version"),
            remote_sync_version=cnf.get("remote_sync_version"),
            local_summary=cnf.get("local_summary"),
            remote_summary=cnf.get("remote_summary"),
            conflicts_out=conflicts_out,
        )


def _execute_table_batch(
    conn_mgr: _SegmentedConnectionManager,
    prepared: Sequence[Dict[str, Any]],
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    outbox_store: Any,
    outbox_db_path: Any,
    conflicts_out: List[Dict[str, Any]],
) -> Dict[str, int]:
    stats = {"pushed": 0, "idempotent": 0, "conflict": 0, "failed": 0}
    if not prepared:
        return stats

    last_exc: Optional[Exception] = None
    schema_healed = False
    for attempt in range(2):
        conn: Any = None
        try:
            conn = conn_mgr.acquire_for_batch()
            allow_compress = conn_mgr.connection_factory is None
            with conn.cursor() as cursor:
                pushed_ids, batch_pushed, batch_idem, batch_cnfs, synced_versions = _run_batch_sql_phase(
                    cursor,
                    prepared,
                    profile_id=profile_id,
                    table_name=table_name,
                    pk_col=pk_col,
                    allow_compress=allow_compress,
                )
            conn.commit()
            conn_mgr.mark_batch_used()
        except Exception as exc:
            last_exc = exc
            is_conn_err = _is_connection_error(exc)
            is_missing_tbl = _is_table_missing_1146_error(exc)
            is_missing_col = _is_column_missing_1054_error(exc)
            logger.warning("云端推送批事务失败 (%s.%s, attempt=%d): %s", profile_id, table_name, attempt + 1, exc)
            _safe_rollback_conn(conn)
            if (is_missing_tbl or is_missing_col) and not schema_healed and attempt == 0 and conn is not None:
                schema_healed = True
                try:
                    if _ensure_missing_schema_on_conn(
                        conn, profile_id, table_name, is_missing_table=is_missing_tbl
                    ):
                        continue
                except Exception as heal_exc:
                    logger.warning("自动补齐缺失云端表结构失败 (%s.%s): %s", profile_id, table_name, heal_exc)
            conn_mgr.reset_broken()
            if is_conn_err and attempt == 0:
                continue
            break

        _persist_batch_results(
            pushed_ids=pushed_ids,
            conflicts=batch_cnfs,
            synced_versions=synced_versions,
            profile_id=profile_id,
            table_name=table_name,
            outbox_store=outbox_store,
            outbox_db_path=outbox_db_path,
            conflicts_out=conflicts_out,
        )
        stats["pushed"] = batch_pushed
        stats["idempotent"] = batch_idem
        stats["conflict"] = len(batch_cnfs)
        return stats

    failed_ids = [cid for item in prepared for cid in item["change_ids"]]
    err_msg = f"{type(last_exc).__name__}: {last_exc}" if last_exc is not None else "batch_push_failed"
    outbox_store.mark_outbox_items(
        failed_ids, "failed", error_code="batch_push_failed", error_message=err_msg, db_path=outbox_db_path
    )
    stats["failed"] = len(prepared)
    return stats


def _write_cloud_sync_run(
    conn_mgr: _SegmentedConnectionManager,
    *,
    profile_id: str,
    device_id: str,
    status: str,
    pushed_count: int,
    conflict_count: int,
    summary_payload: Dict[str, Any],
    started_at: str,
) -> None:
    sql = (
        "INSERT INTO `cloud_sync_runs` "
        "(`device_id`, `direction`, `scope`, `status`, `pushed_count`, `pulled_count`, "
        "`conflict_count`, `summary_json`, `started_at`, `finished_at`) "
        "VALUES (%s, 'push', %s, %s, %s, 0, %s, %s, %s, CURRENT_TIMESTAMP(3))"
    )
    try:
        conn = conn_mgr.get_existing_or_open()
        with conn.cursor() as cursor:
            cursor.execute(
                sql,
                (
                    device_id,
                    profile_id,
                    status,
                    pushed_count,
                    conflict_count,
                    json.dumps(summary_payload, ensure_ascii=False),
                    started_at,
                ),
            )
        conn.commit()
    except Exception as exc:
        logger.warning("写入 cloud_sync_runs 审计记录失败 (%s): %s", profile_id, exc)
        _safe_rollback_conn(conn_mgr.conn)


def _table_batch_limit(table_name: str, requested_batch_size: int) -> int:
    if table_name in _SINGLE_ROW_TABLES:
        return 1
    cap = 50 if table_name in _LARGE_PAYLOAD_TABLES else 250
    return max(1, min(int(requested_batch_size), cap))


def _estimate_item_bytes(item: Dict[str, Any]) -> int:
    payload = item.get("payload")
    if payload is None:
        return 0
    return len(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))


def _iter_byte_bounded_batches(
    table_name: str,
    items: Sequence[Dict[str, Any]],
    max_rows: int,
) -> List[List[Dict[str, Any]]]:
    if max_rows <= 1 or table_name in _SINGLE_ROW_TABLES:
        return [[item] for item in items]
    batches: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    cur_bytes = 0
    for item in items:
        item_bytes = _estimate_item_bytes(item)
        if cur and (len(cur) >= max_rows or cur_bytes + item_bytes > _BATCH_MAX_BYTES):
            batches.append(cur)
            cur = []
            cur_bytes = 0
        cur.append(item)
        cur_bytes += item_bytes
    if cur:
        batches.append(cur)
    return batches


def _emit_progress(
    progress_callback: Optional[Callable[[Dict[str, Any]], None]],
    *,
    profile_id: str,
    dry_run: bool,
    stage: str,
    current_table: str = "",
    processed_rows: int = 0,
    total_rows: int = 0,
    pushed_count: int = 0,
    conflict_count: int = 0,
    failed_count: int = 0,
    started_monotonic: float = 0.0,
) -> None:
    if progress_callback is None:
        return
    percent = (
        100
        if stage == "done"
        else (min(99, int((processed_rows * 100) / total_rows)) if total_rows > 0 else 0)
    )
    elapsed = (
        round(max(0.0, time.monotonic() - started_monotonic), 2)
        if started_monotonic > 0
        else 0.0
    )
    payload: Dict[str, Any] = {
        "profile_id": profile_id,
        "dry_run": bool(dry_run),
        "stage": stage,
        "current_table": current_table,
        "processed_rows": int(processed_rows),
        "total_rows": int(total_rows),
        "percent": percent,
        "pushed_count": int(pushed_count),
        "conflict_count": int(conflict_count),
        "failed_count": int(failed_count),
        "elapsed_sec": elapsed,
    }
    try:
        progress_callback(payload)
    except Exception as exc:
        logger.debug("触发云端推送进度回调异常 (%s): %s", profile_id, exc)


def _execute_all_tables(
    conn_mgr: _SegmentedConnectionManager,
    items_by_table: Dict[str, List[Dict[str, Any]]],
    *,
    pid: str,
    batch_size: int,
    total_rows: int,
    row_mapper: Any,
    outbox_store: Any,
    eff_outbox_db: Any,
    conflicts_out: List[Dict[str, Any]],
    progress_callback: Optional[Callable[[Dict[str, Any]], None]],
    started_mono: float,
    processed_offset: int = 0,
    base_pushed: int = 0,
    base_conflict: int = 0,
    base_failed: int = 0,
) -> Tuple[Dict[str, int], Dict[str, Dict[str, int]]]:
    round_planned = sum(len(items) for items in items_by_table.values())
    totals = {
        "planned": round_planned,
        "pushed": 0,
        "idempotent": 0,
        "conflict": 0,
        "failed": 0,
        "degraded": 0,
    }
    table_breakdown: Dict[str, Dict[str, int]] = {}
    processed_rows = processed_offset

    for table_name in _PUSH_ORDER_BY_PROFILE[pid]:
        table_items = items_by_table.get(table_name)
        if not table_items:
            continue
        pk_col = str(SYNC_TABLE_REGISTRY[(pid, table_name)]["pk_col"])
        tbl_batch_size = _table_batch_limit(table_name, batch_size)
        tbl_stats = {
            "planned": len(table_items),
            "pushed": 0,
            "idempotent": 0,
            "conflict": 0,
            "failed": 0,
            "degraded": 0,
        }

        _emit_progress(
            progress_callback,
            profile_id=pid,
            dry_run=False,
            stage="pushing",
            current_table=table_name,
            processed_rows=processed_rows,
            total_rows=total_rows,
            pushed_count=base_pushed + totals["pushed"],
            conflict_count=base_conflict + totals["conflict"],
            failed_count=base_failed + totals["failed"],
            started_monotonic=started_mono,
        )

        for raw_batch in _iter_byte_bounded_batches(table_name, table_items, tbl_batch_size):
            prepared, degraded_cnt, pre_conflict_cnt = _prepare_batch_items(
                raw_batch,
                profile_id=pid,
                table_name=table_name,
                pk_col=pk_col,
                row_mapper=row_mapper,
                outbox_store=outbox_store,
                outbox_db_path=eff_outbox_db,
                conflicts_out=conflicts_out,
            )
            totals["degraded"] += degraded_cnt
            totals["conflict"] += pre_conflict_cnt
            tbl_stats["degraded"] += degraded_cnt
            tbl_stats["conflict"] += pre_conflict_cnt

            batch_res = _execute_table_batch(
                conn_mgr,
                prepared,
                profile_id=pid,
                table_name=table_name,
                pk_col=pk_col,
                outbox_store=outbox_store,
                outbox_db_path=eff_outbox_db,
                conflicts_out=conflicts_out,
            )
            for key in ("pushed", "idempotent", "conflict", "failed"):
                totals[key] += batch_res[key]
                tbl_stats[key] += batch_res[key]

            processed_rows += len(raw_batch)
            _emit_progress(
                progress_callback,
                profile_id=pid,
                dry_run=False,
                stage="pushing",
                current_table=table_name,
                processed_rows=processed_rows,
                total_rows=total_rows,
                pushed_count=base_pushed + totals["pushed"],
                conflict_count=base_conflict + totals["conflict"],
                failed_count=base_failed + totals["failed"],
                started_monotonic=started_mono,
            )

        table_breakdown[table_name] = tbl_stats

    return totals, table_breakdown


def _safe_count_pending_outbox(outbox_store: Any, pid: str, eff_outbox_db: Any) -> int:
    fn: Optional[Callable[..., Any]] = getattr(outbox_store, "count_pending_outbox", None)
    if fn is None or not callable(fn):
        return 0
    try:
        raw = fn(pid, db_path=eff_outbox_db)
        if isinstance(raw, bool):
            return int(raw)
        if isinstance(raw, (int, float, str)):
            return max(0, int(raw))
        return 0
    except Exception as exc:
        logger.debug("统计剩余 pending Outbox 条数失败 (%s): %s", pid, exc)
        return 0


def _safe_prune_pushed_outbox(outbox_store: Any, pid: str, eff_outbox_db: Any) -> None:
    prune_fn: Optional[Callable[..., Any]] = getattr(outbox_store, "prune_pushed_outbox", None)
    if prune_fn is None or not callable(prune_fn):
        return
    try:
        prune_fn(pid, db_path=eff_outbox_db)
    except Exception as exc:
        logger.debug("推送后自动裁剪已推流水失败 (%s): %s", pid, exc)


def _merge_round_totals(
    totals: Dict[str, int],
    table_breakdown: Dict[str, Dict[str, int]],
    round_totals: Dict[str, int],
    round_breakdown: Dict[str, Dict[str, int]],
) -> None:
    for key in totals:
        totals[key] += round_totals.get(key, 0)
    for tbl, t_stats in round_breakdown.items():
        acc = table_breakdown.setdefault(
            tbl,
            {
                "planned": 0,
                "pushed": 0,
                "idempotent": 0,
                "conflict": 0,
                "failed": 0,
                "degraded": 0,
            },
        )
        for key in acc:
            acc[key] += t_stats.get(key, 0)


def push_outbox_to_cloud(
    profile_id: str,
    *,
    dry_run: bool = True,
    bootstrap_snapshot: bool = False,
    retry_failed: bool = True,
    batch_size: int = 200,
    max_batches_per_conn: int = 200,
    max_conn_seconds: int = 180,
    round_limit: int = 5000,
    max_rounds: int = 20,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
    outbox_db_path: Optional[Union[str, Path]] = None,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """将本地 Outbox 折叠变更增量推送至云端 TiDB（支持 dry_run 绝对只读预演、只读守卫与跨入口互斥锁）。"""
    pid = str(profile_id or "").strip().lower()
    get_tables_for_profile(pid)
    started_mono = time.monotonic()

    outbox_store = _get_outbox_store()
    eff_strain_db = strain_db_path if strain_db_path is not None else outbox_store.DEFAULT_STRAIN_DB_PATH
    eff_seq_db = sequences_db_path if sequences_db_path is not None else outbox_store.DEFAULT_SEQUENCES_DB_PATH
    eff_outbox_db = outbox_db_path if outbox_db_path is not None else strain_db_path

    if dry_run:
        _emit_progress(
            progress_callback,
            profile_id=pid,
            dry_run=True,
            stage="scanning",
            started_monotonic=started_mono,
        )
        preview_res = _run_dry_run_preview(
            pid,
            bootstrap_snapshot=bootstrap_snapshot,
            strain_db_path=eff_strain_db,
            sequences_db_path=eff_seq_db,
            outbox_db_path=eff_outbox_db,
        )
        planned = int(preview_res.get("planned_count") or 0)
        _emit_progress(
            progress_callback,
            profile_id=pid,
            dry_run=True,
            stage="done",
            processed_rows=planned,
            total_rows=planned,
            conflict_count=int(preview_res.get("blocked_count") or 0),
            started_monotonic=started_mono,
        )
        return preview_res

    if not outbox_store.get_sync_enabled(db_path=eff_outbox_db):
        return {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "dry_run": False,
            "error_code": "sync_disabled",
            "error": "云端同步总开关当前处于关闭状态，请先开启同步开关后再执行正式推送。",
        }

    if hasattr(outbox_store, "get_read_only_mode") and outbox_store.get_read_only_mode(db_path=eff_outbox_db):
        return {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "dry_run": False,
            "error_code": "read_only_mode",
            "error": "当前处于只读保护模式，已阻断云端推送。",
        }

    profile_lock = _get_profile_push_lock(pid)
    if not profile_lock.acquire(blocking=False):
        return {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "dry_run": False,
            "error_code": "sync_in_progress",
            "error": f"{pid} 正在执行云端同步推送，请勿重复并发触发。",
        }
    try:
        return _push_outbox_to_cloud_locked(
            pid=pid,
            started_mono=started_mono,
            outbox_store=outbox_store,
            eff_strain_db=eff_strain_db,
            eff_seq_db=eff_seq_db,
            eff_outbox_db=eff_outbox_db,
            bootstrap_snapshot=bootstrap_snapshot,
            retry_failed=retry_failed,
            batch_size=batch_size,
            max_batches_per_conn=max_batches_per_conn,
            max_conn_seconds=max_conn_seconds,
            round_limit=round_limit,
            max_rounds=max_rounds,
            config_service=config_service,
            connection_factory=connection_factory,
            progress_callback=progress_callback,
        )
    finally:
        profile_lock.release()


def _push_outbox_to_cloud_locked(
    *,
    pid: str,
    started_mono: float,
    outbox_store: Any,
    eff_strain_db: Any,
    eff_seq_db: Any,
    eff_outbox_db: Any,
    bootstrap_snapshot: bool,
    retry_failed: bool,
    batch_size: int,
    max_batches_per_conn: int,
    max_conn_seconds: int,
    round_limit: int,
    max_rounds: int,
    config_service: Optional[CloudDbConfigService],
    connection_factory: Optional[Callable[[], Any]],
    progress_callback: Optional[Callable[[Dict[str, Any]], None]],
) -> Dict[str, Any]:

    _emit_progress(
        progress_callback,
        profile_id=pid,
        dry_run=False,
        stage="scanning",
        started_monotonic=started_mono,
    )

    requeued_failed = 0
    if retry_failed and hasattr(outbox_store, "requeue_failed_outbox"):
        requeued_failed = int(outbox_store.requeue_failed_outbox(pid, db_path=eff_outbox_db) or 0)

    if bootstrap_snapshot:
        outbox_store.enqueue_local_snapshot(
            pid,
            strain_db_path=eff_strain_db,
            sequences_db_path=eff_seq_db,
            db_path=eff_outbox_db,
        )

    eff_round_limit = max(1, int(round_limit))
    eff_max_rounds = max(1, int(max_rounds))
    folded_items = outbox_store.fold_pending_outbox(pid, limit=eff_round_limit, db_path=eff_outbox_db)
    if not folded_items:
        _emit_progress(
            progress_callback,
            profile_id=pid,
            dry_run=False,
            stage="done",
            started_monotonic=started_mono,
        )
        return {
            "success": True,
            "ok": True,
            "profile_id": pid,
            "dry_run": False,
            "status": "success",
            "requeued_failed_count": requeued_failed,
            "planned_count": 0,
            "pushed_count": 0,
            "idempotent_count": 0,
            "conflict_count": 0,
            "failed_count": 0,
            "degraded_sequences": 0,
            "reconnect_count": 0,
            "rounds_executed": 0,
            "remaining_pending_count": 0,
            "elapsed_sec": round(max(0.0, time.monotonic() - started_mono), 2),
            "table_breakdown": {},
            "conflicts": [],
        }

    effective: Optional[Dict[str, Any]] = None
    password = ""
    pymysql_mod: Optional[Any] = None
    if connection_factory is None:
        effective, password, err_res = _resolve_cloud_connect_params(pid, config_service)
        if err_res is not None:
            _emit_progress(
                progress_callback,
                profile_id=pid,
                dry_run=False,
                stage="error",
                started_monotonic=started_mono,
            )
            return err_res
        pymysql_mod = _load_pymysql_module()
        if pymysql_mod is None:
            _emit_progress(
                progress_callback,
                profile_id=pid,
                dry_run=False,
                stage="error",
                started_monotonic=started_mono,
            )
            return {
                "success": False,
                "ok": False,
                "profile_id": pid,
                "dry_run": False,
                "error_code": "driver_missing",
                "error": "缺少 PyMySQL 驱动，请安装 requirements.txt 中的 PyMySQL。",
            }

    row_mapper = _get_row_mapper()
    device_id = str(outbox_store.get_device_id(db_path=eff_outbox_db) or "")
    started_at = _utc_now_str()

    conn_mgr = _SegmentedConnectionManager(
        profile_id=pid,
        max_batches_per_conn=max_batches_per_conn,
        max_conn_seconds=max_conn_seconds,
        effective=effective,
        password=password,
        pymysql_mod=pymysql_mod,
        connection_factory=connection_factory,
    )

    totals: Dict[str, int] = {
        "planned": 0,
        "pushed": 0,
        "idempotent": 0,
        "conflict": 0,
        "failed": 0,
        "degraded": 0,
    }
    table_breakdown: Dict[str, Dict[str, int]] = {}
    conflicts_out: List[Dict[str, Any]] = []
    initial_pending_est = max(
        len(folded_items),
        _safe_count_pending_outbox(outbox_store, pid, eff_outbox_db),
    )
    total_rows = initial_pending_est
    processed_rows_acc = 0
    rounds_executed = 0
    remaining_pending_count = 0
    prev_round_sig: Optional[Tuple[str, ...]] = None

    try:
        current_items: List[Dict[str, Any]] = list(folded_items)
        for _round_idx in range(eff_max_rounds):
            if not current_items:
                break
            round_sig = tuple(
                cid
                for item in current_items
                for cid in (item.get("change_ids") or [str(item.get("entity_id") or "")])
            )
            if prev_round_sig is not None and round_sig == prev_round_sig:
                break
            prev_round_sig = round_sig

            items_by_table: Dict[str, List[Dict[str, Any]]] = {}
            for item in current_items:
                tbl = str(item.get("table_name") or "")
                if (pid, tbl) in SYNC_TABLE_REGISTRY:
                    items_by_table.setdefault(tbl, []).append(item)

            round_count = sum(len(v) for v in items_by_table.values())
            if round_count == 0:
                break

            total_rows = max(total_rows, processed_rows_acc + round_count)
            round_totals, round_breakdown = _execute_all_tables(
                conn_mgr,
                items_by_table,
                pid=pid,
                batch_size=batch_size,
                total_rows=total_rows,
                row_mapper=row_mapper,
                outbox_store=outbox_store,
                eff_outbox_db=eff_outbox_db,
                conflicts_out=conflicts_out,
                progress_callback=progress_callback,
                started_mono=started_mono,
                processed_offset=processed_rows_acc,
                base_pushed=totals["pushed"],
                base_conflict=totals["conflict"],
                base_failed=totals["failed"],
            )
            rounds_executed += 1
            processed_rows_acc += round_count
            _merge_round_totals(totals, table_breakdown, round_totals, round_breakdown)

            # 若本轮未满单轮折叠上限或零推进，无需再拉下一轮
            if len(current_items) < eff_round_limit:
                break
            if round_totals["pushed"] == 0 and round_totals["conflict"] == 0:
                break
            if rounds_executed >= eff_max_rounds:
                break
            current_items = outbox_store.fold_pending_outbox(
                pid, limit=eff_round_limit, db_path=eff_outbox_db
            )

        remaining_pending_count = _safe_count_pending_outbox(outbox_store, pid, eff_outbox_db)
        if totals["pushed"] > 0:
            _safe_prune_pushed_outbox(outbox_store, pid, eff_outbox_db)

        run_status = "success"
        if totals["failed"] > 0 and totals["pushed"] == 0:
            run_status = "failed"
        elif totals["conflict"] > 0 or totals["failed"] > 0 or remaining_pending_count > 0:
            run_status = "partial"

        summary_payload: Dict[str, Any] = {
            "profile_id": pid,
            "status": run_status,
            "planned_count": totals["planned"],
            "pushed_count": totals["pushed"],
            "idempotent_count": totals["idempotent"],
            "conflict_count": totals["conflict"],
            "failed_count": totals["failed"],
            "degraded_sequences": totals["degraded"],
            "reconnect_count": conn_mgr.reconnect_count,
            "rounds_executed": rounds_executed,
            "remaining_pending_count": remaining_pending_count,
            "table_breakdown": table_breakdown,
        }
        if conn_mgr.conn is not None:
            _write_cloud_sync_run(
                conn_mgr,
                profile_id=pid,
                device_id=device_id,
                status=run_status,
                pushed_count=totals["pushed"],
                conflict_count=totals["conflict"],
                summary_payload=summary_payload,
                started_at=started_at,
            )
    finally:
        conn_mgr.close()

    _emit_progress(
        progress_callback,
        profile_id=pid,
        dry_run=False,
        stage="done",
        processed_rows=processed_rows_acc,
        total_rows=max(total_rows, processed_rows_acc),
        pushed_count=totals["pushed"],
        conflict_count=totals["conflict"],
        failed_count=totals["failed"],
        started_monotonic=started_mono,
    )

    result = {
        "success": totals["failed"] == 0,
        "ok": totals["failed"] == 0,
        "profile_id": pid,
        "dry_run": False,
        "status": run_status,
        "requeued_failed_count": requeued_failed,
        "planned_count": totals["planned"],
        "pushed_count": totals["pushed"],
        "idempotent_count": totals["idempotent"],
        "conflict_count": totals["conflict"],
        "failed_count": totals["failed"],
        "degraded_sequences": totals["degraded"],
        "reconnect_count": conn_mgr.reconnect_count,
        "rounds_executed": rounds_executed,
        "remaining_pending_count": remaining_pending_count,
        "elapsed_sec": round(max(0.0, time.monotonic() - started_mono), 2),
        "table_breakdown": table_breakdown,
        "conflicts": conflicts_out,
    }
    outbox_store.save_last_push_summary(pid, result, db_path=eff_outbox_db)
    return result


__all__ = ["push_outbox_to_cloud"]
