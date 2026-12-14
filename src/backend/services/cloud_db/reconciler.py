# -*- coding: utf-8 -*-
"""
TiDB Cloud 单集群双库（biobank_bacterial / biobank_viral）每日低频全量哈希对账与定点补拉自愈引擎（Phase 2C / T03）。

职责边界：
- 仅对云端 TiDB 执行轻量只读分页扫描（仅投影主键、sync_version、updated_at、deleted_at，严禁拉取大字段）；
- 计算确定性表级 SHA-256 摘要，与本地 cloud_sync_entity_versions 逐实体比对，识别缺失、版本滞后与未传播软删；
- auto_heal=True 时按 chunk_size=100 定点 IN (...) 补拉完整行并经 local_applier 落盘，随后刷新 payload_hash（确保 0 乒乓）；
- 持久化对账摘要到 cloud_sync_state，供前端状态页及排障审计使用。
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db import hash_diff_engine, local_applier, outbox_store, pull_engine, push_engine
from src.backend.services.cloud_db.schema_registry import (
    SYNC_TABLE_REGISTRY,
    get_tables_for_profile,
)
from src.backend.services.cloud_db_config_service import CloudDbConfigService

logger = logging.getLogger(__name__)

_SCAN_PAGE_SIZE = 1000
_HEAL_CHUNK_SIZE = 100


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _resolve_read_deps(
    profile_id: str,
    config_service: Optional[CloudDbConfigService],
    connection_factory: Optional[Callable[[], Any]],
) -> Tuple[Optional[Dict[str, Any]], str, Optional[Any], Optional[Dict[str, Any]]]:
    if connection_factory is not None:
        return None, "", None, None
    effective, password, err_res = push_engine._resolve_cloud_connect_params(
        profile_id, config_service
    )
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


def _exec_readonly_select(
    conn_mgr: Any,
    sql: str,
    params: Tuple[Any, ...],
    cols: Sequence[str],
) -> List[Dict[str, Any]]:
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


def _scan_cloud_table_metadata(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
) -> List[Dict[str, Any]]:
    """按主键游标轻量分页扫描云端单表，仅读取元数据列。"""
    cols = [pk_col, "sync_version", "updated_at", "deleted_at"]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    collected: List[Dict[str, Any]] = []
    last_pk: Optional[str] = None

    while True:
        if last_pk is None:
            sql = (
                f"SELECT {col_sql} FROM `{table_name}` "
                f"ORDER BY `{pk_col}` ASC LIMIT %s"
            )
            params: Tuple[Any, ...] = (_SCAN_PAGE_SIZE,)
        else:
            sql = (
                f"SELECT {col_sql} FROM `{table_name}` "
                f"WHERE `{pk_col}` > %s ORDER BY `{pk_col}` ASC LIMIT %s"
            )
            params = (last_pk, _SCAN_PAGE_SIZE)

        page = _exec_readonly_select(conn_mgr, sql, params, cols)
        if not page:
            break
        collected.extend(page)
        last_pk = str(page[-1].get(pk_col) or "")
        if len(page) < _SCAN_PAGE_SIZE:
            break

    return collected


def _load_local_entity_baselines(
    strain_conn: sqlite3.Connection,
    *,
    db_target: str,
    table_name: str,
) -> Dict[str, Dict[str, Any]]:
    rows = strain_conn.execute(
        """
        SELECT entity_id, remote_sync_version, remote_updated_at, is_deleted
        FROM cloud_sync_entity_versions
        WHERE db_target = ? AND table_name = ?
        """,
        (db_target, table_name),
    ).fetchall()
    result: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        eid = str(row["entity_id"] or "").strip()
        if not eid:
            continue
        result[eid] = {
            "remote_sync_version": int(row["remote_sync_version"] or 1),
            "remote_updated_at": str(row["remote_updated_at"] or ""),
            "is_deleted": bool(row["is_deleted"]),
        }
    return result


def _compute_table_digest(
    active_count: int,
    max_updated_at: str,
    entries: Sequence[Tuple[str, int, str, str]],
) -> str:
    """根据非删除行数、最大更新时间与逐实体四元组生成确定性 SHA-256 摘要。"""
    hasher = hashlib.sha256()
    hasher.update(f"active={active_count};max_updated={max_updated_at}\n".encode("utf-8"))
    for eid, sync_ver, del_flag_or_ts, updated_ts in sorted(entries, key=lambda x: x[0]):
        line = f"{eid}|{sync_ver}|{del_flag_or_ts}|{updated_ts}\n"
        hasher.update(line.encode("utf-8"))
    return hasher.hexdigest()


def _compare_cloud_and_local_table(
    cloud_rows: Sequence[Dict[str, Any]],
    local_baselines: Dict[str, Dict[str, Any]],
    *,
    pk_col: str,
) -> Dict[str, Any]:
    cloud_entries: List[Tuple[str, int, str, str]] = []
    cloud_active = 0
    cloud_deleted = 0
    max_updated_at = ""

    missing_local_ids: List[str] = []
    stale_version_ids: List[str] = []
    unpropagated_delete_ids: List[str] = []

    for row in cloud_rows:
        eid = str(row.get(pk_col) or "").strip()
        if not eid:
            continue
        sync_ver = max(1, int(row.get("sync_version") or 1))
        updated_ts = local_applier.format_remote_ts(row.get("updated_at"))
        is_del = local_applier._is_row_deleted(row)
        del_mark = "1" if is_del else "0"

        if updated_ts and updated_ts > max_updated_at:
            max_updated_at = updated_ts
        if is_del:
            cloud_deleted += 1
        else:
            cloud_active += 1
        cloud_entries.append((eid, sync_ver, del_mark, updated_ts))

        baseline = local_baselines.get(eid)
        if is_del:
            if baseline is not None and not baseline["is_deleted"]:
                unpropagated_delete_ids.append(eid)
            continue

        if baseline is None or baseline["is_deleted"]:
            missing_local_ids.append(eid)
            continue

        local_ver = baseline["remote_sync_version"]
        local_updated = baseline["remote_updated_at"]
        if sync_ver > local_ver or (
            sync_ver == local_ver and updated_ts and updated_ts > local_updated
        ):
            stale_version_ids.append(eid)

    local_entries: List[Tuple[str, int, str, str]] = []
    local_active = 0
    local_max_updated = ""
    for eid, b in local_baselines.items():
        is_del_b = bool(b["is_deleted"])
        if not is_del_b:
            local_active += 1
        u_ts = str(b["remote_updated_at"] or "")
        if u_ts and u_ts > local_max_updated:
            local_max_updated = u_ts
        local_entries.append(
            (eid, int(b["remote_sync_version"]), "1" if is_del_b else "0", u_ts)
        )

    cloud_digest = _compute_table_digest(cloud_active, max_updated_at, cloud_entries)
    local_digest = _compute_table_digest(local_active, local_max_updated, local_entries)
    missing_local_ids.sort()
    stale_version_ids.sort()
    unpropagated_delete_ids.sort()
    drift_count = (
        len(missing_local_ids) + len(stale_version_ids) + len(unpropagated_delete_ids)
    )

    return {
        "cloud_active_rows": cloud_active,
        "cloud_deleted_rows": cloud_deleted,
        "local_active_rows": local_active,
        "max_updated_at": max_updated_at,
        "cloud_digest": cloud_digest,
        "local_digest": local_digest,
        "missing_local_ids": missing_local_ids,
        "stale_version_ids": stale_version_ids,
        "unpropagated_delete_ids": unpropagated_delete_ids,
        "drift_count": drift_count,
        "healed_count": 0,
    }


def _heal_table_drifts(
    conn_mgr: Any,
    strain_conn: sqlite3.Connection,
    seq_conn: sqlite3.Connection,
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    drift_ids: Sequence[str],
    available_cols: Optional[Set[str]] = None,
) -> int:
    if not drift_ids:
        return 0
    cols = push_engine._build_select_columns(profile_id, table_name)
    if available_cols:
        cols = [c for c in cols if c in available_cols]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    healed_total = 0

    for idx in range(0, len(drift_ids), _HEAL_CHUNK_SIZE):
        chunk = list(drift_ids[idx : idx + _HEAL_CHUNK_SIZE])
        placeholders = ", ".join(["%s"] * len(chunk))
        sql = (
            f"SELECT {col_sql} FROM `{table_name}` "
            f"WHERE `{pk_col}` IN ({placeholders})"
        )
        fetched_rows = _exec_readonly_select(conn_mgr, sql, tuple(chunk), cols)
        if not fetched_rows:
            continue
        apply_res = local_applier.apply_pulled_page_in_tx(
            strain_conn,
            seq_conn,
            db_target=profile_id,
            table_name=table_name,
            rows=fetched_rows,
        )
        seq_conn.commit()
        strain_conn.commit()
        healed_total += int(apply_res["total"])

    return healed_total


def run_hash_reconciliation(
    profile_id: str,
    *,
    target_mode: str = "shadow",
    auto_heal: bool = True,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
    max_batches_per_conn: int = 200,
    max_conn_seconds: int = 180,
) -> Dict[str, Any]:
    """执行全量轻量元数据扫描、表级 SHA-256 摘要比对及可选的定点补拉自愈（T03）。"""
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

    effective, password, pymysql_mod, err_res = _resolve_read_deps(
        pid, config_service, connection_factory
    )
    if err_res is not None:
        err_res["target_mode"] = mode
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

    table_list = push_engine._PUSH_ORDER_BY_PROFILE[pid]
    table_digests: Dict[str, Dict[str, Any]] = {}
    total_cloud_rows = 0
    total_local_rows = 0
    total_drift_count = 0
    total_healed_count = 0
    missing_tables: List[str] = []
    healed_tables: List[str] = []
    hash_pruning_enabled = False
    buckets_scanned_total = 0
    diff_buckets_total = 0

    try:
        table_summaries: Optional[Dict[str, Tuple[int, str]]] = None
        columns_by_table: Dict[str, Set[str]] = {}
        three_tier_res: Optional[Dict[str, Any]] = None
        saved_watermarks = outbox_store.load_hash_watermarks(pid, db_path=eff_strain_db)

        with closing(sqlite3.connect(eff_strain_db)) as strain_conn, closing(
            sqlite3.connect(eff_seq_db)
        ) as seq_conn:
            strain_conn.row_factory = sqlite3.Row
            seq_conn.row_factory = sqlite3.Row
            strain_conn.execute("PRAGMA busy_timeout=5000")
            seq_conn.execute("PRAGMA busy_timeout=5000")

            three_tier_res = hash_diff_engine.evaluate_tables_with_three_tier_diff(
                conn_mgr,
                strain_conn,
                profile_id=pid,
                table_list=table_list,
                saved_watermarks=saved_watermarks,
                prod_active_ids_by_table=None,
            )
            if three_tier_res is not None:
                hash_pruning_enabled = True
                missing_tables = list(three_tier_res["missing_tables"])
                columns_by_table = {}
            elif connection_factory is None:
                table_summaries, missing_tables, columns_by_table = pull_engine._probe_cloud_table_summaries(
                    conn_mgr, table_list
                )
            missing_set = set(missing_tables)

            for table_name in table_list:
                if table_name in missing_set:
                    table_digests[table_name] = {
                        "cloud_active_rows": 0,
                        "cloud_deleted_rows": 0,
                        "local_active_rows": 0,
                        "max_updated_at": "",
                        "cloud_digest": "",
                        "local_digest": "",
                        "missing_local_ids": [],
                        "stale_version_ids": [],
                        "unpropagated_delete_ids": [],
                        "drift_count": 0,
                        "healed_count": 0,
                        "missing_remote_table": True,
                    }
                    continue
                pk_col = str(SYNC_TABLE_REGISTRY[(pid, table_name)]["pk_col"])
                if three_tier_res is not None:
                    diff_info = three_tier_res["resolved_diffs"][table_name]
                    c_ts, _c_tot = three_tier_res["cloud_watermarks"].get(table_name, ("", 0))
                    buckets_scanned_total += int(diff_info["buckets_scanned"])
                    diff_buckets_total += int(diff_info["diff_buckets"])
                    miss_ids = list(diff_info["cloud_only_ids"])
                    stale_ids = list(diff_info["version_drift_ids"])
                    del_ids = list(diff_info["unpropagated_delete_ids"])
                    tbl_report: Dict[str, Any] = {
                        "cloud_active_rows": int(diff_info["cloud_active_rows"]),
                        "cloud_deleted_rows": int(diff_info["cloud_deleted_rows"]),
                        "local_active_rows": int(diff_info["local_active_rows"]),
                        "max_updated_at": c_ts,
                        "cloud_digest": f"{diff_info['compare_method']}:{diff_info['cloud_active_rows']}",
                        "local_digest": f"{diff_info['compare_method']}:{diff_info['local_active_rows']}",
                        "compare_method": str(diff_info["compare_method"]),
                        "buckets_scanned": int(diff_info["buckets_scanned"]),
                        "diff_buckets": int(diff_info["diff_buckets"]),
                        "missing_local_ids": miss_ids,
                        "stale_version_ids": stale_ids,
                        "unpropagated_delete_ids": del_ids,
                        "drift_count": len(miss_ids) + len(stale_ids) + len(del_ids),
                        "healed_count": 0,
                    }
                else:
                    baselines = _load_local_entity_baselines(
                        strain_conn, db_target=pid, table_name=table_name
                    )
                    tbl_summary = table_summaries.get(table_name) if table_summaries is not None else None
                    if tbl_summary is not None and tbl_summary[0] == 0:
                        cloud_meta: List[Dict[str, Any]] = []
                    else:
                        cloud_meta = _scan_cloud_table_metadata(
                            conn_mgr, table_name=table_name, pk_col=pk_col
                        )
                    tbl_report = _compare_cloud_and_local_table(
                        cloud_meta, baselines, pk_col=pk_col
                    )

                drift_ids = sorted(
                    set(tbl_report["missing_local_ids"])
                    | set(tbl_report["stale_version_ids"])
                    | set(tbl_report["unpropagated_delete_ids"])
                )
                if auto_heal and drift_ids:
                    if table_name not in columns_by_table and three_tier_res is not None:
                        columns_by_table.update(
                            hash_diff_engine.fetch_cloud_columns_for_tables(conn_mgr, [table_name])
                        )
                    avail_cols = columns_by_table.get(table_name)
                    healed = _heal_table_drifts(
                        conn_mgr,
                        strain_conn,
                        seq_conn,
                        profile_id=pid,
                        table_name=table_name,
                        pk_col=pk_col,
                        drift_ids=drift_ids,
                        available_cols=(avail_cols if avail_cols else None),
                    )
                    tbl_report["healed_count"] = healed
                    total_healed_count += healed
                    if healed > 0:
                        healed_tables.append(table_name)
                        if three_tier_res is not None and healed >= len(drift_ids):
                            post_baselines = _load_local_entity_baselines(
                                strain_conn, db_target=pid, table_name=table_name
                            )
                            post_fp = hash_diff_engine.compute_local_table_fingerprint(post_baselines)
                            c_ts, c_tot = three_tier_res["cloud_watermarks"].get(table_name, ("", 0))
                            if post_fp[0] + post_fp[1] == c_tot:
                                three_tier_res["updated_watermarks"][table_name] = (
                                    hash_diff_engine._make_watermark_record(c_ts, c_tot, post_fp)
                                )

                total_cloud_rows += int(tbl_report["cloud_active_rows"])
                total_local_rows += int(tbl_report["local_active_rows"])
                total_drift_count += int(tbl_report["drift_count"])
                table_digests[table_name] = tbl_report

        if three_tier_res is not None:
            outbox_store.save_hash_watermarks(
                pid, three_tier_res["updated_watermarks"], db_path=eff_strain_db
            )

        if auto_heal and total_healed_count > 0:
            local_applier.refresh_pulled_entity_hashes(
                pid,
                strain_db_path=eff_strain_db,
                sequences_db_path=eff_seq_db,
                outbox_db_path=eff_strain_db,
                only_tables=healed_tables or None,
            )
    except Exception as exc:
        logger.warning("全量哈希对账失败 (%s, mode=%s): %s", pid, mode, exc)
        return {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "target_mode": mode,
            "error_code": "reconcile_failed",
            "error": str(exc),
            "total_cloud_rows": total_cloud_rows,
            "total_local_rows": total_local_rows,
            "drift_count": total_drift_count,
            "healed_count": total_healed_count,
            "reconnect_count": conn_mgr.reconnect_count,
            "table_digests": table_digests,
        }
    finally:
        conn_mgr.close()

    summary: Dict[str, Any] = {
        "success": True,
        "ok": True,
        "profile_id": pid,
        "target_mode": mode,
        "auto_heal": bool(auto_heal),
        "strain_db_path": str(eff_strain_db),
        "sequences_db_path": str(eff_seq_db),
        "total_cloud_rows": total_cloud_rows,
        "total_local_rows": total_local_rows,
        "drift_count": total_drift_count,
        "healed_count": total_healed_count,
        "hash_pruning_enabled": hash_pruning_enabled,
        "buckets_scanned": buckets_scanned_total,
        "diff_buckets": diff_buckets_total,
        "reconnect_count": conn_mgr.reconnect_count,
        "elapsed_sec": round(max(0.0, time.monotonic() - started_mono), 2),
        "missing_tables": missing_tables,
        "table_digests": table_digests,
        "checked_at": _utc_now_iso(),
    }
    outbox_store.save_last_reconcile_summary(pid, summary, db_path=eff_strain_db)
    return summary


__all__ = ["run_hash_reconciliation"]
