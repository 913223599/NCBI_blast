# -*- coding: utf-8 -*-
"""
Phase 1 TiDB Cloud 幂等 Schema 迁移器与结构自检服务。

职责边界：
- 基于 schema_registry 声明式创建 biobank_bacterial / biobank_viral 云端表结构；
- 强制校验 TiDB 引擎版本（可显式放行）、数据库白名单名、TLS/UTC 会话参数；
- 严禁执行任何 DROP TABLE / DROP DATABASE 语句，支持 dry_run 预览与 schema diff。
"""

from __future__ import annotations

import importlib.util
import logging
import re
import ssl
import sys
from typing import Any, Dict, List, Optional, Set, Tuple

from src.backend.services.cloud_db.schema_registry import (
    TableSpec,
    get_schema_meta,
    get_tables_for_profile,
)
from src.backend.services.cloud_db_config_service import (
    CloudDbConfigService,
    get_cloud_db_config_service,
)

logger = logging.getLogger(__name__)

_SAFE_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_MIGRATION_DESCRIPTION = "Phase 1 TiDB single-cluster dual-database baseline schema (v2.1)"
_AUTH_MIGRATION_DESCRIPTION = "Phase 3 TiDB auth service baseline schema (auth_v2 with invite codes)"


def _validate_database_name(database: str) -> str:
    cleaned = str(database or "").strip()
    if not cleaned or not _SAFE_DB_NAME_RE.fullmatch(cleaned):
        raise ValueError(
            f"非法的数据库名称 '{database}'，仅允许字母、数字与下划线 ([A-Za-z0-9_]+)"
        )
    return cleaned


def _load_pymysql_module() -> Optional[Any]:
    """延迟加载 PyMySQL；测试可通过 find_spec 返回 None 触发优雅降级。"""
    cached = sys.modules.get("pymysql")
    if cached is not None and getattr(cached, "__spec__", None) is None:
        return cached
    try:
        spec = importlib.util.find_spec("pymysql")
    except (ImportError, ValueError, AttributeError):
        return None
    if spec is None:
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
        logger.debug("加载 certifi CA 证书失败，回退系统证书库: %s", exc)
        return None


def _build_ssl_context(ssl_mode: str, custom_ca_path: str) -> Optional[ssl.SSLContext]:
    mode = str(ssl_mode or "verify_identity").strip()
    if mode == "disabled":
        return None
    cafile = _resolve_ca_file(custom_ca_path)
    ctx = ssl.create_default_context(cafile=cafile)
    if mode == "verify_identity":
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
    elif mode == "verify_ca":
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
    else:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _build_failure(
    profile_id: str,
    error_code: str,
    error_message: str,
    **extra: Any,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "success": False,
        "ok": False,
        "profile_id": profile_id,
        "error_code": error_code,
        "error": error_message,
    }
    payload.update(extra)
    return payload


def _resolve_connection_params(
    profile_id: str,
    config_service: Optional[CloudDbConfigService],
) -> Tuple[Optional[Dict[str, Any]], str, Optional[Dict[str, Any]]]:
    pid = str(profile_id or "").strip().lower()
    get_tables_for_profile(pid)

    svc = config_service or get_cloud_db_config_service()
    effective, password = svc._resolve_effective_probe_params(pid, None)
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
            _build_failure(
                pid,
                "invalid_config",
                f"请先填写完整云库连接参数: {', '.join(missing)}",
            ),
        )

    try:
        effective["database"] = _validate_database_name(str(effective["database"]))
    except ValueError as exc:
        return None, "", _build_failure(pid, "invalid_config", str(exc))

    return effective, password, None


def _open_connection(pymysql_mod: Any, effective: Dict[str, Any], password: str) -> Any:
    connect_kwargs: Dict[str, Any] = {
        "host": effective["host"],
        "port": int(effective["port"]),
        "user": effective["username"],
        "password": password,
        "connect_timeout": int(effective["connect_timeout_sec"]),
        "read_timeout": int(effective["read_timeout_sec"]),
        "write_timeout": int(effective["write_timeout_sec"]),
        "charset": "utf8mb4",
        "autocommit": True,
        "init_command": "SET time_zone = '+00:00'",
    }
    ssl_ctx = _build_ssl_context(
        str(effective.get("ssl_mode", "verify_identity")),
        str(effective.get("ssl_ca_path", "")),
    )
    if ssl_ctx is not None:
        connect_kwargs["ssl"] = ssl_ctx
    return pymysql_mod.connect(**connect_kwargs)


def _check_tidb_version(cursor: Any) -> Tuple[str, bool]:
    cursor.execute("SELECT VERSION()")
    row = cursor.fetchone()
    version_str = str(row[0] or "") if row else ""
    return version_str, ("tidb" in version_str.lower())


def _fetch_existing_schema_objects(
    cursor: Any,
    database: str,
) -> Tuple[Set[str], Dict[str, Set[str]], Dict[str, Set[str]]]:
    cursor.execute(
        "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s",
        (database,),
    )
    existing_tables: Set[str] = {str(r[0]) for r in cursor.fetchall() if r and r[0]}

    cursor.execute(
        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s",
        (database,),
    )
    columns_by_table: Dict[str, Set[str]] = {}
    for row in cursor.fetchall():
        if row and row[0] and row[1]:
            columns_by_table.setdefault(str(row[0]), set()).add(str(row[1]))

    cursor.execute(
        "SELECT TABLE_NAME, INDEX_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = %s",
        (database,),
    )
    indexes_by_table: Dict[str, Set[str]] = {}
    for row in cursor.fetchall():
        if row and row[0] and row[1]:
            indexes_by_table.setdefault(str(row[0]), set()).add(str(row[1]))

    return existing_tables, columns_by_table, indexes_by_table


def _fetch_applied_migrations(cursor: Any, existing_tables: Set[str]) -> List[Dict[str, str]]:
    if "schema_migrations" not in existing_tables:
        return []
    cursor.execute(
        "SELECT version, description, checksum, applied_by, applied_at "
        "FROM `schema_migrations` ORDER BY applied_at ASC"
    )
    records: List[Dict[str, str]] = []
    for row in cursor.fetchall():
        if not row:
            continue
        records.append(
            {
                "version": str(row[0] or ""),
                "description": str(row[1] or ""),
                "checksum": str(row[2] or ""),
                "applied_by": str(row[3] or ""),
                "applied_at": str(row[4] or ""),
            }
        )
    return records


def _diff_tables(
    tables: Tuple[TableSpec, ...],
    existing_tables: Set[str],
    columns_by_table: Dict[str, Set[str]],
    indexes_by_table: Dict[str, Set[str]],
) -> Tuple[List[str], Dict[str, List[str]], Dict[str, List[str]]]:
    missing_tables: List[str] = []
    missing_columns: Dict[str, List[str]] = {}
    missing_indexes: Dict[str, List[str]] = {}

    for spec in tables:
        if spec.name not in existing_tables:
            missing_tables.append(spec.name)
            continue
        present_cols = columns_by_table.get(spec.name, set())
        miss_cols = [col for col in spec.required_columns if col not in present_cols]
        if miss_cols:
            missing_columns[spec.name] = miss_cols

        present_idx = indexes_by_table.get(spec.name, set())
        miss_idx = [idx for idx in spec.required_indexes if idx not in present_idx]
        if miss_idx:
            missing_indexes[spec.name] = miss_idx

    return missing_tables, missing_columns, missing_indexes


def _collect_schema_state(
    conn: Any,
    cursor: Any,
    profile_id: str,
    database: str,
) -> Dict[str, Any]:
    tables = get_tables_for_profile(profile_id)
    cursor.execute(
        "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME = %s",
        (database,),
    )
    schema_exists = cursor.fetchone() is not None

    if not schema_exists:
        missing_tables = [spec.name for spec in tables]
        return {
            "schema_exists": False,
            "existing_tables": [],
            "missing_tables": missing_tables,
            "missing_columns": {},
            "missing_indexes": {},
            "applied_migrations": [],
            "schema_ready": False,
            "current_migration_applied": False,
        }

    conn.select_db(database)
    existing_tables, columns_by_table, indexes_by_table = _fetch_existing_schema_objects(
        cursor, database
    )
    missing_tables, missing_columns, missing_indexes = _diff_tables(
        tables, existing_tables, columns_by_table, indexes_by_table
    )
    applied_migrations = _fetch_applied_migrations(cursor, existing_tables)
    schema_ready = not missing_tables and not missing_columns and not missing_indexes
    schema_version, _ = get_schema_meta(profile_id)
    current_applied = any(item["version"] == schema_version for item in applied_migrations)

    return {
        "schema_exists": True,
        "existing_tables": sorted(existing_tables),
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
        "missing_indexes": missing_indexes,
        "applied_migrations": applied_migrations,
        "schema_ready": schema_ready,
        "current_migration_applied": current_applied,
    }


def _record_migration_if_needed(
    cursor: Any,
    applied_by: str,
    profile_id: str = "bacterial",
) -> bool:
    schema_version, schema_checksum = get_schema_meta(profile_id)
    desc = _AUTH_MIGRATION_DESCRIPTION if profile_id == "auth" else _MIGRATION_DESCRIPTION
    cursor.execute(
        "SELECT version, checksum FROM `schema_migrations` WHERE version = %s",
        (schema_version,),
    )
    if cursor.fetchone() is not None:
        return False
    cursor.execute(
        "INSERT INTO `schema_migrations` (version, description, checksum, applied_by) "
        "VALUES (%s, %s, %s, %s)",
        (schema_version, desc, schema_checksum, applied_by),
    )
    return True


def _serialize_explain_rows(rows: List[Tuple[Any, ...]]) -> List[str]:
    return [" | ".join(str(cell) for cell in row) for row in rows]


def _run_explain_checks(cursor: Any, profile_id: str) -> List[Dict[str, Any]]:
    if profile_id == "auth":
        queries: Tuple[Tuple[str, str, str, str], ...] = (
            (
                "auth_users",
                "username",
                "uk_au_username",
                "EXPLAIN SELECT id, username FROM `auth_users` WHERE username = 'admin'",
            ),
            (
                "auth_sessions",
                "token_sha256",
                "uk_as_token_sha256",
                "EXPLAIN SELECT id, user_id FROM `auth_sessions` "
                "WHERE token_sha256 = '0000000000000000000000000000000000000000000000000000000000000000'",
            ),
            (
                "auth_invite_codes",
                "code_sha256",
                "uk_aic_code_sha256",
                "EXPLAIN SELECT id, role FROM `auth_invite_codes` "
                "WHERE code_sha256 = '0000000000000000000000000000000000000000000000000000000000000000'",
            ),
        )
    else:
        main_table = "bacterial_samples" if profile_id == "bacterial" else "viral_samples"
        expected_sample_uk = (
            "uk_bs_active_sample_code" if profile_id == "bacterial" else "uk_vs_active_sample_code"
        )
        expected_slot_uk = (
            "uk_bsso_active_slot" if profile_id == "bacterial" else "uk_vsso_active_slot"
        )
        queries = (
            (
                main_table,
                "active_sample_code",
                expected_sample_uk,
                f"EXPLAIN SELECT id, sample_code FROM `{main_table}` WHERE active_sample_code = 'QDBA0001'",
            ),
            (
                "sample_slot_occupancies",
                "active_slot_key",
                expected_slot_uk,
                "EXPLAIN SELECT id, sample_id FROM `sample_slot_occupancies` WHERE active_slot_key = 'QDBA-AE#061'",
            ),
        )
    results: List[Dict[str, Any]] = []
    for table_name, col_name, expected_index, sql in queries:
        cursor.execute(sql)
        plan_rows = _serialize_explain_rows(list(cursor.fetchall()))
        joined = "\n".join(plan_rows)
        index_hit = expected_index in joined or (
            "Point_Get" in joined and col_name in joined
        )
        results.append(
            {
                "table": table_name,
                "column": col_name,
                "expected_index": expected_index,
                "sql": sql,
                "index_hit": index_hit,
                "plan_rows": plan_rows,
            }
        )
    return results


def inspect_schema(
    profile_id: str,
    config_service: Optional[CloudDbConfigService] = None,
) -> Dict[str, Any]:
    """只读检查云库表、必选列、必选索引及 schema_migrations 状态。"""
    pid = str(profile_id or "").strip().lower()
    effective, password, err_resp = _resolve_connection_params(pid, config_service)
    if err_resp is not None or effective is None:
        return err_resp or _build_failure(pid, "invalid_config", "连接参数无效")

    pymysql_mod = _load_pymysql_module()
    if pymysql_mod is None:
        return _build_failure(
            pid,
            "driver_missing",
            "缺少 PyMySQL 驱动，请安装 requirements.txt 中的 PyMySQL。",
        )

    database = str(effective["database"])
    try:
        conn = _open_connection(pymysql_mod, effective, password)
    except Exception as exc:
        logger.warning("云库 [%s] inspect_schema 连接失败: %s", pid, exc)
        return _build_failure(pid, "connect_failed", f"{type(exc).__name__}: {exc}")

    try:
        with conn.cursor() as cur:
            server_version, is_tidb = _check_tidb_version(cur)
            state = _collect_schema_state(conn, cur, pid, database)
    except Exception as exc:
        logger.warning("云库 [%s] inspect_schema 查询失败: %s", pid, exc)
        return _build_failure(pid, "inspect_failed", f"{type(exc).__name__}: {exc}")
    finally:
        conn.close()

    schema_version, schema_checksum = get_schema_meta(pid)
    return {
        "success": True,
        "ok": True,
        "profile_id": pid,
        "database": database,
        "server_version": server_version,
        "is_tidb": is_tidb,
        "schema_version": schema_version,
        "schema_checksum": schema_checksum,
        **state,
    }


def apply_migrations(
    profile_id: str,
    *,
    dry_run: bool = False,
    run_explain_checks: bool = True,
    allow_non_tidb: bool = False,
    config_service: Optional[CloudDbConfigService] = None,
) -> Dict[str, Any]:
    """执行幂等建库建表迁移，支持只读 dry_run 预览与 EXPLAIN 索引验证。"""
    pid = str(profile_id or "").strip().lower()
    effective, password, err_resp = _resolve_connection_params(pid, config_service)
    if err_resp is not None or effective is None:
        return err_resp or _build_failure(pid, "invalid_config", "连接参数无效")

    pymysql_mod = _load_pymysql_module()
    if pymysql_mod is None:
        return _build_failure(
            pid,
            "driver_missing",
            "缺少 PyMySQL 驱动，请安装 requirements.txt 中的 PyMySQL。",
        )

    database = str(effective["database"])
    tables = get_tables_for_profile(pid)
    schema_version, schema_checksum = get_schema_meta(pid)
    table_map = {spec.name: spec for spec in tables}

    try:
        conn = _open_connection(pymysql_mod, effective, password)
    except Exception as exc:
        logger.warning("云库 [%s] apply_migrations 连接失败: %s", pid, exc)
        return _build_failure(pid, "connect_failed", f"{type(exc).__name__}: {exc}")

    try:
        with conn.cursor() as cur:
            server_version, is_tidb = _check_tidb_version(cur)
            if not is_tidb and not allow_non_tidb:
                return _build_failure(
                    pid,
                    "unsupported_engine",
                    f"目标数据库引擎非 TiDB ({server_version})，AUTO_RANDOM 与 VIRTUAL 索引需 TiDB 或显式传 allow_non_tidb=True。",
                    database=database,
                    server_version=server_version,
                    is_tidb=False,
                )

            pre_state = _collect_schema_state(conn, cur, pid, database)
            planned_tables = list(pre_state["missing_tables"])
            planned_statements = [table_map[name].ddl for name in planned_tables]
            planned_alter_statements: List[str] = []
            if pre_state["schema_exists"]:
                existing_tables_set, existing_cols_map, _ = _fetch_existing_schema_objects(cur, database)
                for spec in tables:
                    if spec.name in existing_tables_set and spec.column_migrations:
                        present = existing_cols_map.get(spec.name, set())
                        for col_name, col_def in spec.column_migrations:
                            if col_name not in present:
                                stmt = f"ALTER TABLE `{spec.name}` ADD COLUMN `{col_name}` {col_def}"
                                planned_alter_statements.append(stmt)
                                planned_statements.append(stmt)

            if dry_run:
                return {
                    "success": True,
                    "ok": True,
                    "dry_run": True,
                    "profile_id": pid,
                    "database": database,
                    "server_version": server_version,
                    "is_tidb": is_tidb,
                    "schema_version": schema_version,
                    "schema_checksum": schema_checksum,
                    "planned_tables": planned_tables,
                    "planned_statements": planned_statements,
                    "applied_tables": [],
                    "migration_recorded": False,
                    "explain_checks": [],
                    **pre_state,
                }

            if not pre_state["schema_exists"]:
                cur.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{database}` "
                    "DEFAULT CHARACTER SET utf8mb4 DEFAULT COLLATE utf8mb4_unicode_ci"
                )
            conn.select_db(database)

            applied_tables: List[str] = []
            for table_name in planned_tables:
                cur.execute(table_map[table_name].ddl)
                applied_tables.append(table_name)
            for alter_stmt in planned_alter_statements:
                cur.execute(alter_stmt)

            migration_recorded = _record_migration_if_needed(
                cur, f"{effective['username']}@migrator", pid
            )
            post_state = _collect_schema_state(conn, cur, pid, database)
            explain_checks = (
                _run_explain_checks(cur, pid)
                if run_explain_checks and post_state["schema_ready"]
                else []
            )
    except Exception as exc:
        logger.warning("云库 [%s] apply_migrations 执行失败: %s", pid, exc)
        return _build_failure(pid, "migration_failed", f"{type(exc).__name__}: {exc}")
    finally:
        conn.close()

    return {
        "success": True,
        "ok": True,
        "dry_run": False,
        "profile_id": pid,
        "database": database,
        "server_version": server_version,
        "is_tidb": is_tidb,
        "schema_version": schema_version,
        "schema_checksum": schema_checksum,
        "planned_tables": planned_tables,
        "planned_statements": planned_statements,
        "applied_tables": applied_tables,
        "migration_recorded": migration_recorded,
        "explain_checks": explain_checks,
        **post_state,
    }
