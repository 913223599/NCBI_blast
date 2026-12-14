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

import json
import logging
import sqlite3
import time
import zlib
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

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
    req = max(1, min(int(requested_page_size), 500))
    if table_name == "freezers":
        return min(req, 10)
    if table_name in _LARGE_PULL_TABLES:
        return min(req, 50)
    return req


def _parse_utc_ts(ts_text: str) -> Optional[datetime]:
    cleaned = str(ts_text or "").strip().replace("T", " ").rstrip("Z")
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(cleaned[:26], fmt)
        except ValueError:
            continue
    return None


def _is_max_ts_older_than_lookback(max_ts: str, last_cursor_ts: str, lookback_sec: int = 60) -> bool:
    if not last_cursor_ts:
        return False
    if not max_ts:
        return True
    dt_max = _parse_utc_ts(max_ts)
    dt_cur = _parse_utc_ts(last_cursor_ts)
    if dt_max is None or dt_cur is None:
        return False
    return dt_max < (dt_cur - timedelta(seconds=lookback_sec))


def _probe_cloud_table_summaries(
    conn_mgr: Any,
    table_list: Sequence[str],
) -> Tuple[Optional[Dict[str, Tuple[int, str]]], List[str], Dict[str, Set[str]]]:
    """通过 2 次轻量只读查询探测云端已存在表、各表实际列集合及 (行数, MAX(updated_at))，跳过空表/未变更表并隔离缺表缺列。"""
    if not table_list:
        return {}, [], {}
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        try:
            conn = conn_mgr.acquire_for_batch()
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE()"
                )
                col_rows = cursor.fetchall() or []
            conn_mgr.mark_batch_used()

            columns_by_table: Dict[str, Set[str]] = {}
            for row in col_rows:
                if row and len(row) >= 2 and row[0] and row[1]:
                    columns_by_table.setdefault(str(row[0]), set()).add(str(row[1]))
                elif row and len(row) == 1 and row[0]:
                    # 兼容仅返回 TABLE_NAME 的简化测试桩
                    columns_by_table.setdefault(str(row[0]), set())

            existing_set = set(columns_by_table.keys())
            missing = [t for t in table_list if t not in existing_set]
            present = [t for t in table_list if t in existing_set]
            if not present:
                return {}, missing, columns_by_table

            union_sql = " UNION ALL ".join(
                f"SELECT '{tbl}' AS table_name, COUNT(*) AS row_count, MAX(`updated_at`) AS max_updated_at FROM `{tbl}`"
                for tbl in present
            )
            with conn.cursor() as cursor:
                cursor.execute(union_sql)
                rows = cursor.fetchall() or []
            conn_mgr.mark_batch_used()

            summary: Dict[str, Tuple[int, str]] = {}
            for row in rows:
                if not row or len(row) < 3:
                    continue
                tname = str(row[0] or "")
                cnt = int(row[1] or 0)
                max_ts = local_applier.format_remote_ts(row[2]) if row[2] is not None else ""
                if tname:
                    summary[tname] = (cnt, max_ts)
            return summary, missing, columns_by_table
        except Exception as exc:
            last_exc = exc
            if push_engine._is_connection_error(exc) and attempt == 0:
                conn_mgr.reset_broken()
                continue
            logger.debug("表级聚合摘要预探不可用，回退常规逐表分页拉取: %s", exc)
            return None, [], {}
    logger.debug("表级聚合摘要预探失败 (%s)，回退常规拉取", last_exc)
    return None, [], {}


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
    available_cols: Optional[Set[str]] = None,
) -> Tuple[str, Tuple[Any, ...], List[str]]:
    cols = push_engine._build_select_columns(profile_id, table_name)
    if available_cols:
        cols = [c for c in cols if c in available_cols]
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


def _decode_compressed_page_blob(blob: Any, pk_col: str) -> List[Dict[str, Any]]:
    if blob is None:
        return []
    raw_bytes = bytes(blob)
    if len(raw_bytes) <= 4:
        return []
    decompressed = zlib.decompress(raw_bytes[4:])
    parsed = json.loads(decompressed.decode("utf-8"))
    if not isinstance(parsed, list):
        return []
    rows = [item for item in parsed if isinstance(item, dict)]
    rows.sort(
        key=lambda r: (
            local_applier.format_remote_ts(r.get("updated_at")),
            str(r.get(pk_col) or ""),
        )
    )
    return rows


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
    available_cols: Optional[Set[str]] = None,
    use_page_compression: bool = False,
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
        available_cols=available_cols,
    )
    if use_page_compression and cols:
        kv_expr = ", ".join(f"'{c}', `{c}`" for c in cols)
        comp_sql = f"SELECT COMPRESS(JSON_ARRAYAGG(JSON_OBJECT({kv_expr}))) FROM ({sql}) AS _p"
        for attempt in range(2):
            try:
                conn = conn_mgr.acquire_for_batch()
                with conn.cursor() as cursor:
                    cursor.execute(comp_sql, params)
                    comp_row = cursor.fetchone()
                conn_mgr.mark_batch_used()
                blob = comp_row[0] if comp_row else None
                return _decode_compressed_page_blob(blob, pk_col)
            except Exception as exc:
                if push_engine._is_connection_error(exc) and attempt == 0:
                    conn_mgr.reset_broken()
                    continue
                logger.debug("整页压缩拉取回退至常规分页 (%s.%s): %s", profile_id, table_name, exc)
                break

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
    table_summary: Optional[Tuple[int, str]] = None,
    available_cols: Optional[Set[str]] = None,
    use_page_compression: bool = False,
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

    # 若预探摘要表明云端为空表或最大更新时间严格早于回溯窗口且无断点续传，0 RTT 直接推进游标跳过
    if table_summary is not None and not (page_ts and page_pk):
        row_cnt, max_updated_ts = table_summary
        if row_cnt == 0 or _is_max_ts_older_than_lookback(max_updated_ts, last_cursor_ts, lookback_sec=60):
            outbox_store.commit_table_cursor_in_tx(
                strain_conn,
                device_id=device_id,
                db_target=profile_id,
                table_name=table_name,
                final_cursor_ts=upper_bound,
                final_cursor_pk=last_cursor_pk,
                pulled_rows=0,
            )
            strain_conn.commit()
            return {
                "pulled": 0,
                "deleted": 0,
                "pages": 0,
                "skipped": True,
                "cursor_ts": upper_bound,
                "cursor_pk": last_cursor_pk,
            }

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
            available_cols=available_cols,
            use_page_compression=use_page_compression,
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

    final_ts = upper_bound if (not page_ts or upper_bound >= page_ts) else page_ts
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
    page_size: int = 500,
    reset_cursors: bool = False,
    max_batches_per_conn: int = 200,
    max_conn_seconds: int = 180,
    use_table_summary_probe: Optional[bool] = None,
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
    missing_tables: List[str] = []
    missing_columns: Dict[str, List[str]] = {}
    skipped_tables: List[str] = []
    pulled_tables: List[str] = []
    enable_summary_probe = (
        bool(use_table_summary_probe)
        if use_table_summary_probe is not None
        else (connection_factory is None)
    )
    use_page_compression = connection_factory is None

    try:
        server_upper_bound = _fetch_server_upper_bound(conn_mgr)
        table_summaries: Optional[Dict[str, Tuple[int, str]]] = None
        columns_by_table: Dict[str, Set[str]] = {}
        if enable_summary_probe:
            table_summaries, missing_tables, columns_by_table = _probe_cloud_table_summaries(
                conn_mgr, table_list
            )
        missing_set = set(missing_tables)

        with closing(sqlite3.connect(eff_strain_db)) as strain_conn, closing(
            sqlite3.connect(eff_seq_db)
        ) as seq_conn:
            strain_conn.row_factory = sqlite3.Row
            seq_conn.row_factory = sqlite3.Row
            strain_conn.execute("PRAGMA busy_timeout=5000")
            seq_conn.execute("PRAGMA busy_timeout=5000")

            for idx, tbl in enumerate(table_list):
                if tbl in missing_set:
                    table_breakdown[tbl] = {
                        "pulled": 0,
                        "deleted": 0,
                        "pages": 0,
                        "missing_remote_table": True,
                    }
                    continue
                avail_cols = columns_by_table.get(tbl)
                if avail_cols:
                    expected_cols = push_engine._build_select_columns(pid, tbl)
                    miss_cols = [c for c in expected_cols if c not in avail_cols]
                    if miss_cols:
                        missing_columns[tbl] = miss_cols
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
                    table_summary=(table_summaries.get(tbl) if table_summaries is not None else None),
                    available_cols=(avail_cols if avail_cols else None),
                    use_page_compression=use_page_compression,
                )
                tbl_pulled = int(tbl_res["pulled"])
                total_pulled += tbl_pulled
                total_deleted += int(tbl_res["deleted"])
                if tbl_res.get("skipped"):
                    skipped_tables.append(tbl)
                if tbl_pulled > 0:
                    pulled_tables.append(tbl)
                table_breakdown[tbl] = tbl_res

        if pulled_tables:
            local_applier.refresh_pulled_entity_hashes(
                pid,
                strain_db_path=eff_strain_db,
                sequences_db_path=eff_seq_db,
                outbox_db_path=eff_strain_db,
                only_tables=pulled_tables,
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
        "elapsed_sec": round(max(0.0, time.monotonic() - started_mono), 2),
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
        "skipped_tables": skipped_tables,
        "table_breakdown": table_breakdown,
    }
    outbox_store.save_last_pull_summary(pid, result, db_path=eff_strain_db)
    return result


__all__ = ["pull_cloud_to_local"]
