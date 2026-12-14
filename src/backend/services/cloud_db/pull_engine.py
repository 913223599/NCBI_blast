# -*- coding: utf-8 -*-
"""
TiDB Cloud 单集群双库（biobank_bacterial / biobank_viral）Phase 2B 只读游标拉取引擎。

职责边界：
- 仅对云端 TiDB 执行只读 SELECT（绝不发送任何云端写入语句）；
- 按服务端 CURRENT_TIMESTAMP(3) 上界 + 60 秒回溯 + (updated_at, <pk>) 复合键分页拉取；
- 支持单页原子落盘、in_flight_* 断网续传断点（T04）与分段连接复用；
- 通过 local_applier 无损反向落盘至 shadow 或 production SQLite（0 乒乓回推）；
- PyMySQL / certifi 延迟导入并复用 push_engine 连接参数解析，确保离线 CI 无外部依赖通过。
"""

from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from src.backend.services.cloud_db import local_applier, outbox_store, push_engine
from src.backend.services.cloud_db.schema_registry import (
    SYNC_TABLE_REGISTRY,
    get_tables_for_profile,
)
from src.backend.services.cloud_db_config_service import CloudDbConfigService

logger = logging.getLogger(__name__)

_LARGE_PULL_TABLES: frozenset[str] = frozenset(
    {
        "bacterial_sequences",
        "viral_sequences",
        "phage_assay_curves",
        "preservation_batches",
    }
)


def _table_page_limit(table_name: str, requested_page_size: int) -> int:
    req = max(1, min(int(requested_page_size), 200))
    if table_name == "freezers":
        return 1
    if table_name in _LARGE_PULL_TABLES:
        return min(req, 20)
    return req


def _emit_pull_progress(
    progress_callback: Optional[Callable[[Dict[str, Any]], None]],
    *,
    profile_id: str,
    target_mode: str,
    stage: str,
    current_table: str = "",
    completed_tables: int = 0,
    total_tables: int = 0,
    pulled_count: int = 0,
    deleted_count: int = 0,
    started_monotonic: float = 0.0,
) -> None:
    if progress_callback is None:
        return
    percent = (
        100
        if stage == "done"
        else (min(99, int((completed_tables * 100) / total_tables)) if total_tables > 0 else 0)
    )
    elapsed = (
        round(max(0.0, time.monotonic() - started_monotonic), 2)
        if started_monotonic > 0
        else 0.0
    )
    payload: Dict[str, Any] = {
        "profile_id": profile_id,
        "target_mode": target_mode,
        "stage": stage,
        "current_table": current_table,
        "completed_tables": int(completed_tables),
        "total_tables": int(total_tables),
        "pulled_count": int(pulled_count),
        "deleted_count": int(deleted_count),
        "percent": percent,
        "elapsed_sec": elapsed,
    }
    try:
        progress_callback(payload)
    except Exception as exc:
        logger.debug("触发云端拉取进度回调异常 (%s): %s", profile_id, exc)


def _fetch_server_upper_bound(conn_mgr: Any) -> str:
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        try:
            conn = conn_mgr.acquire_for_batch()
            with conn.cursor() as cursor:
                cursor.execute("SELECT CURRENT_TIMESTAMP(3)")
                row = cursor.fetchone()
            conn_mgr.mark_batch_used()
            val = row[0] if row else None
            ts = local_applier.format_remote_ts(val)
            if ts:
                return ts
            raise RuntimeError("云端未返回有效 CURRENT_TIMESTAMP(3)")
        except Exception as exc:
            last_exc = exc
            if push_engine._is_connection_error(exc) and attempt == 0:
                conn_mgr.reset_broken()
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _build_page_query(
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    last_cursor_ts: str,
    upper_bound_ts: str,
    page_ts: str,
    page_pk: str,
    page_size: int,
) -> Tuple[str, Tuple[Any, ...], List[str]]:
    cols = push_engine._build_select_columns(profile_id, table_name)
    col_sql = ", ".join(f"`{c}`" for c in cols)
    if page_ts and page_pk:
        sql = (
            f"SELECT {col_sql} FROM `{table_name}` "
            f"WHERE (`updated_at`, `{pk_col}`) > (%s, %s) AND `updated_at` <= %s "
            f"ORDER BY `updated_at` ASC, `{pk_col}` ASC LIMIT %s"
        )
        return sql, (page_ts, page_pk, upper_bound_ts, page_size), cols
    if last_cursor_ts:
        sql = (
            f"SELECT {col_sql} FROM `{table_name}` "
            f"WHERE `updated_at` >= DATE_SUB(%s, INTERVAL 60 SECOND) AND `updated_at` <= %s "
            f"ORDER BY `updated_at` ASC, `{pk_col}` ASC LIMIT %s"
        )
        return sql, (last_cursor_ts, upper_bound_ts, page_size), cols
    sql = (
        f"SELECT {col_sql} FROM `{table_name}` "
        f"WHERE `updated_at` <= %s "
        f"ORDER BY `updated_at` ASC, `{pk_col}` ASC LIMIT %s"
    )
    return sql, (upper_bound_ts, page_size), cols


def _fetch_single_page(
    conn_mgr: Any,
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    last_cursor_ts: str,
    upper_bound_ts: str,
    page_ts: str,
    page_pk: str,
    page_size: int,
) -> List[Dict[str, Any]]:
    sql, params, cols = _build_page_query(
        profile_id=profile_id,
        table_name=table_name,
        pk_col=pk_col,
        last_cursor_ts=last_cursor_ts,
        upper_bound_ts=upper_bound_ts,
        page_ts=page_ts,
        page_pk=page_pk,
        page_size=page_size,
    )
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        try:
            conn = conn_mgr.acquire_for_batch()
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                rows = push_engine._cursor_rows_to_dicts(cursor, cols)
            conn_mgr.mark_batch_used()
            return rows
        except Exception as exc:
            last_exc = exc
            if push_engine._is_connection_error(exc) and attempt == 0:
                conn_mgr.reset_broken()
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _pull_single_table(
    conn_mgr: Any,
    strain_conn: sqlite3.Connection,
    seq_conn: sqlite3.Connection,
    *,
    profile_id: str,
    device_id: str,
    table_name: str,
    server_upper_bound: str,
    requested_page_size: int,
) -> Dict[str, Any]:
    pk_col = str(SYNC_TABLE_REGISTRY[(profile_id, table_name)]["pk_col"])
    eff_page_size = _table_page_limit(table_name, requested_page_size)

    cursor_state = outbox_store.begin_table_pull_in_tx(
        strain_conn,
        device_id=device_id,
        db_target=profile_id,
        table_name=table_name,
        upper_bound_ts=server_upper_bound,
    )
    strain_conn.commit()

    upper_bound = cursor_state["in_flight_upper_bound_ts"] or server_upper_bound
    last_cursor_ts = cursor_state["last_cursor_ts"]
    last_cursor_pk = cursor_state["last_cursor_pk"]
    page_ts = cursor_state["in_flight_page_ts"]
    page_pk = cursor_state["in_flight_page_pk"]

    tbl_pulled = 0
    tbl_deleted = 0
    pages = 0

    while True:
        page_rows = _fetch_single_page(
            conn_mgr,
            profile_id=profile_id,
            table_name=table_name,
            pk_col=pk_col,
            last_cursor_ts=last_cursor_ts,
            upper_bound_ts=upper_bound,
            page_ts=page_ts,
            page_pk=page_pk,
            page_size=eff_page_size,
        )
        if not page_rows:
            break

        pages += 1
        apply_res = local_applier.apply_pulled_page_in_tx(
            strain_conn,
            seq_conn,
            db_target=profile_id,
            table_name=table_name,
            rows=page_rows,
        )
        tbl_pulled += int(apply_res["total"])
        tbl_deleted += int(apply_res["deleted"])

        page_ts = local_applier.format_remote_ts(page_rows[-1].get("updated_at"))
        page_pk = str(page_rows[-1].get(pk_col) or "")

        seq_conn.commit()
        outbox_store.save_pull_checkpoint_in_tx(
            strain_conn,
            device_id=device_id,
            db_target=profile_id,
            table_name=table_name,
            upper_bound_ts=upper_bound,
            page_last_ts=page_ts,
            page_last_pk=page_pk,
            page_rows=len(page_rows),
        )
        strain_conn.commit()

        if len(page_rows) < eff_page_size:
            break

    final_ts = page_ts if page_ts else upper_bound
    final_pk = page_pk if page_pk else last_cursor_pk
    outbox_store.commit_table_cursor_in_tx(
        strain_conn,
        device_id=device_id,
        db_target=profile_id,
        table_name=table_name,
        final_cursor_ts=final_ts,
        final_cursor_pk=final_pk,
        pulled_rows=tbl_pulled,
    )
    strain_conn.commit()

    return {
        "pulled": tbl_pulled,
        "deleted": tbl_deleted,
        "pages": pages,
        "cursor_ts": final_ts,
        "cursor_pk": final_pk,
    }


def _resolve_read_connection_deps(
    profile_id: str,
    config_service: Optional[CloudDbConfigService],
    connection_factory: Optional[Callable[[], Any]],
) -> Tuple[Optional[Dict[str, Any]], str, Optional[Any], Optional[Dict[str, Any]]]:
    if connection_factory is not None:
        return None, "", None, None
    effective, password, err_res = push_engine._resolve_cloud_connect_params(profile_id, config_service)
    if err_res is not None:
        return None, "", None, err_res
    pymysql_mod = push_engine._load_pymysql_module()
    if pymysql_mod is None:
        return (
            None,
            "",
            None,
            {
                "success": False,
                "ok": False,
                "profile_id": profile_id,
                "error_code": "driver_missing",
                "error": "缺少 PyMySQL 驱动，请安装 requirements.txt 中的 PyMySQL。",
            },
        )
    return effective, password, pymysql_mod, None


def pull_cloud_to_local(
    profile_id: str,
    *,
    target_mode: str = "shadow",
    page_size: int = 200,
    reset_cursors: bool = False,
    max_batches_per_conn: int = 200,
    max_conn_seconds: int = 180,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """只读拉取云端 TiDB 表增量至本地 shadow 或 production SQLite（0 乒乓回推，支持 T04 断点续传）。"""
    pid = str(profile_id or "").strip().lower()
    get_tables_for_profile(pid)
    mode = str(target_mode or "shadow").strip().lower()
    started_mono = time.monotonic()

    eff_strain_db, eff_seq_db = local_applier.resolve_target_db_paths(
        mode,
        strain_db_path=strain_db_path,
        sequences_db_path=sequences_db_path,
    )
    local_applier.ensure_local_biobank_schema(eff_strain_db, eff_seq_db)
    if reset_cursors:
        outbox_store.clear_table_cursors(pid, db_path=eff_strain_db)

    device_id = str(outbox_store.get_device_id(db_path=eff_strain_db) or "")
    table_list = push_engine._PUSH_ORDER_BY_PROFILE[pid]
    total_tables = len(table_list)

    _emit_pull_progress(
        progress_callback,
        profile_id=pid,
        target_mode=mode,
        stage="scanning",
        total_tables=total_tables,
        started_monotonic=started_mono,
    )

    effective, password, pymysql_mod, err_res = _resolve_read_connection_deps(
        pid, config_service, connection_factory
    )
    if err_res is not None:
        err_res["target_mode"] = mode
        _emit_pull_progress(
            progress_callback,
            profile_id=pid,
            target_mode=mode,
            stage="error",
            total_tables=total_tables,
            started_monotonic=started_mono,
        )
        return err_res

    conn_mgr = push_engine._SegmentedConnectionManager(
        profile_id=pid,
        max_batches_per_conn=max_batches_per_conn,
        max_conn_seconds=max_conn_seconds,
        effective=effective,
        password=password,
        pymysql_mod=pymysql_mod,
        connection_factory=connection_factory,
    )

    total_pulled = 0
    total_deleted = 0
    table_breakdown: Dict[str, Dict[str, Any]] = {}

    try:
        server_upper_bound = _fetch_server_upper_bound(conn_mgr)
        with closing(sqlite3.connect(eff_strain_db)) as strain_conn, closing(
            sqlite3.connect(eff_seq_db)
        ) as seq_conn:
            strain_conn.row_factory = sqlite3.Row
            seq_conn.row_factory = sqlite3.Row
            strain_conn.execute("PRAGMA busy_timeout=5000")
            seq_conn.execute("PRAGMA busy_timeout=5000")

            for idx, tbl in enumerate(table_list):
                _emit_pull_progress(
                    progress_callback,
                    profile_id=pid,
                    target_mode=mode,
                    stage="pulling",
                    current_table=tbl,
                    completed_tables=idx,
                    total_tables=total_tables,
                    pulled_count=total_pulled,
                    deleted_count=total_deleted,
                    started_monotonic=started_mono,
                )
                tbl_res = _pull_single_table(
                    conn_mgr,
                    strain_conn,
                    seq_conn,
                    profile_id=pid,
                    device_id=device_id,
                    table_name=tbl,
                    server_upper_bound=server_upper_bound,
                    requested_page_size=page_size,
                )
                total_pulled += int(tbl_res["pulled"])
                total_deleted += int(tbl_res["deleted"])
                table_breakdown[tbl] = tbl_res

        local_applier.refresh_pulled_entity_hashes(
            pid,
            strain_db_path=eff_strain_db,
            sequences_db_path=eff_seq_db,
            outbox_db_path=eff_strain_db,
        )
    except Exception as exc:
        logger.warning("云端拉取中途失败 (%s, mode=%s): %s", pid, mode, exc)
        _emit_pull_progress(
            progress_callback,
            profile_id=pid,
            target_mode=mode,
            stage="error",
            total_tables=total_tables,
            pulled_count=total_pulled,
            deleted_count=total_deleted,
            started_monotonic=started_mono,
        )
        return {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "target_mode": mode,
            "error_code": "pull_interrupted",
            "error": str(exc),
            "pulled_count": total_pulled,
            "deleted_count": total_deleted,
            "reconnect_count": conn_mgr.reconnect_count,
            "table_breakdown": table_breakdown,
        }
    finally:
        conn_mgr.close()

    _emit_pull_progress(
        progress_callback,
        profile_id=pid,
        target_mode=mode,
        stage="done",
        completed_tables=total_tables,
        total_tables=total_tables,
        pulled_count=total_pulled,
        deleted_count=total_deleted,
        started_monotonic=started_mono,
    )

    result: Dict[str, Any] = {
        "success": True,
        "ok": True,
        "profile_id": pid,
        "target_mode": mode,
        "strain_db_path": str(eff_strain_db),
        "sequences_db_path": str(eff_seq_db),
        "upper_bound_ts": server_upper_bound,
        "pulled_count": total_pulled,
        "deleted_count": total_deleted,
        "reconnect_count": conn_mgr.reconnect_count,
        "table_breakdown": table_breakdown,
    }
    outbox_store.save_last_pull_summary(pid, result, db_path=eff_strain_db)
    return result


__all__ = ["pull_cloud_to_local"]
