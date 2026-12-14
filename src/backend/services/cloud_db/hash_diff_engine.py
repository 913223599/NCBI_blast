# -*- coding: utf-8 -*-
"""
TiDB Cloud 分层哈希对比与按需分块拉取引擎 (hash_diff_engine)。

三层剪枝机制（大幅节省 TiDB Serverless RU 与公网下行流量）：
- L1 表级聚合哈希：单条 UNION ALL SQL 对全部同步表计算
  (active_cnt, deleted_cnt, active_ver_sum, active_xor_crc, deleted_xor_crc)，
  与本地生产表 + cloud_sync_entity_versions 计算的逐位一致指纹比对，一致表 0 行拉取直接跳过；
- L2 分块哈希定位：仅对 L1 不一致的大表按 MOD(CRC32(pk), N) 分桶执行 1 条 GROUP BY 聚合，
  精准锁定存在差异的分块（小表 <= 200 行直接 1 块省 RTT）；
- L3 按需拉取差异明细：仅拉取差异分块元数据定位精确差异主键，再按 IN (...) 分片只拉取真正不一致的完整行。
"""

from __future__ import annotations

import logging
import sqlite3
import time
import zlib
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db import local_applier, outbox_store, pull_engine, push_engine, row_mapper
from src.backend.services.cloud_db.schema_registry import SYNC_TABLE_REGISTRY, get_tables_for_profile
from src.backend.services.cloud_db_config_service import CloudDbConfigService

logger = logging.getLogger(__name__)

HashFingerprint = Tuple[int, int, int, int, int]
_ZERO_FINGERPRINT: HashFingerprint = (0, 0, 0, 0, 0)
_BUCKET_TARGET_ROWS = 200
_MAX_BUCKETS = 64
_FETCH_CHUNK_SIZE = 100


def crc32_u32(text: str) -> int:
    """与 TiDB/MySQL CRC32(UTF-8) 逐位一致的无符号 32 位校验值。"""
    return zlib.crc32(text.encode("utf-8")) & 0xFFFFFFFF


def compute_bucket_count(estimated_rows: int) -> int:
    """根据表规模确定分块桶数：小表 <=200 行不拆分，大表按约 200 行/桶拆分（上限 64 桶）。"""
    rows = max(0, int(estimated_rows))
    if rows <= _BUCKET_TARGET_ROWS:
        return 1
    return min(_MAX_BUCKETS, max(4, (rows + _BUCKET_TARGET_ROWS - 1) // _BUCKET_TARGET_ROWS))


def compute_local_table_fingerprint(
    baselines: Mapping[str, Mapping[str, Any]],
) -> HashFingerprint:
    """基于本地 cloud_sync_entity_versions 计算与 TiDB L1 SQL 逐位一致的五元组指纹。"""
    act_cnt = del_cnt = act_ver_sum = act_xor = del_xor = 0
    for eid, info in baselines.items():
        ver = max(1, int(info.get("remote_sync_version") or 1))
        crc = crc32_u32(f"{eid}|{ver}")
        if info.get("is_deleted"):
            del_cnt += 1
            del_xor ^= crc
        else:
            act_cnt += 1
            act_ver_sum += ver
            act_xor ^= crc
    return (act_cnt, del_cnt, act_ver_sum, act_xor, del_xor)


def compute_local_bucket_fingerprints(
    baselines: Mapping[str, Mapping[str, Any]],
    bucket_count: int,
) -> Dict[int, HashFingerprint]:
    """按与 TiDB MOD(CRC32(pk), bucket_count) 相同规则计算本地各分块五元组指纹。"""
    buckets: Dict[int, List[int]] = {}
    for eid, info in baselines.items():
        bid = crc32_u32(eid) % bucket_count
        acc = buckets.get(bid)
        if acc is None:
            acc = [0, 0, 0, 0, 0]
            buckets[bid] = acc
        ver = max(1, int(info.get("remote_sync_version") or 1))
        crc = crc32_u32(f"{eid}|{ver}")
        if info.get("is_deleted"):
            acc[1] += 1
            acc[4] ^= crc
        else:
            acc[0] += 1
            acc[2] += ver
            acc[3] ^= crc
    return {bid: (v[0], v[1], v[2], v[3], v[4]) for bid, v in buckets.items()}


def _exec_query_rows(conn_mgr: Any, sql: str, params: Tuple[Any, ...] = ()) -> List[Tuple[Any, ...]]:
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        try:
            conn = conn_mgr.acquire_for_batch()
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                rows = list(cursor.fetchall() or [])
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


def probe_cloud_table_fingerprints(
    conn_mgr: Any,
    profile_id: str,
    table_list: Sequence[str],
) -> Tuple[Optional[Dict[str, HashFingerprint]], List[str], Dict[str, Set[str]]]:
    """L1：1 次列探测 + 1 条 UNION ALL 聚合 SQL 一次性拉取云端所有同步表五元组指纹。"""
    if not table_list:
        return {}, [], {}
    try:
        col_rows = _exec_query_rows(
            conn_mgr,
            "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE()",
        )
        columns_by_table: Dict[str, Set[str]] = {}
        for row in col_rows:
            if row and len(row) >= 2 and row[0] and row[1]:
                columns_by_table.setdefault(str(row[0]), set()).add(str(row[1]))
            elif row and len(row) == 1 and row[0]:
                columns_by_table.setdefault(str(row[0]), set())

        existing = set(columns_by_table.keys())
        missing = [t for t in table_list if t not in existing]
        present = [t for t in table_list if t in existing]
        if not present:
            return {}, missing, columns_by_table

        parts: List[str] = []
        for tbl in present:
            pk_col = str(SYNC_TABLE_REGISTRY[(profile_id, tbl)]["pk_col"])
            parts.append(
                f"SELECT '{tbl}' AS table_name, "
                "COALESCE(SUM(CASE WHEN `deleted_at` IS NULL THEN 1 ELSE 0 END), 0) AS active_cnt, "
                "COALESCE(SUM(CASE WHEN `deleted_at` IS NOT NULL THEN 1 ELSE 0 END), 0) AS deleted_cnt, "
                "COALESCE(SUM(CASE WHEN `deleted_at` IS NULL THEN `sync_version` ELSE 0 END), 0) AS active_ver_sum, "
                f"COALESCE(BIT_XOR(CASE WHEN `deleted_at` IS NULL THEN CRC32(CONCAT(`{pk_col}`, '|', `sync_version`)) ELSE 0 END), 0) AS active_xor_crc, "
                f"COALESCE(BIT_XOR(CASE WHEN `deleted_at` IS NOT NULL THEN CRC32(CONCAT(`{pk_col}`, '|', `sync_version`)) ELSE 0 END), 0) AS deleted_xor_crc "
                f"FROM `{tbl}`"
            )
        rows = _exec_query_rows(conn_mgr, " UNION ALL ".join(parts))
        fingerprints: Dict[str, HashFingerprint] = {}
        for row in rows:
            if not row or len(row) < 6:
                continue
            tname = str(row[0] or "")
            if tname:
                fingerprints[tname] = (
                    int(row[1] or 0),
                    int(row[2] or 0),
                    int(row[3] or 0),
                    int(row[4] or 0),
                    int(row[5] or 0),
                )
        return fingerprints, missing, columns_by_table
    except Exception as exc:
        logger.debug("L1 云端表级聚合哈希不可用，回退常规扫描 (%s): %s", profile_id, exc)
        return None, [], {}


def probe_cloud_bucket_fingerprints(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
    bucket_count: int,
) -> Dict[int, HashFingerprint]:
    """L2：单条 GROUP BY MOD(CRC32(pk), N) 聚合 SQL 获取云端分块五元组指纹。"""
    sql = (
        f"SELECT MOD(CRC32(`{pk_col}`), {int(bucket_count)}) AS bucket_id, "
        "COALESCE(SUM(CASE WHEN `deleted_at` IS NULL THEN 1 ELSE 0 END), 0) AS active_cnt, "
        "COALESCE(SUM(CASE WHEN `deleted_at` IS NOT NULL THEN 1 ELSE 0 END), 0) AS deleted_cnt, "
        "COALESCE(SUM(CASE WHEN `deleted_at` IS NULL THEN `sync_version` ELSE 0 END), 0) AS active_ver_sum, "
        f"COALESCE(BIT_XOR(CASE WHEN `deleted_at` IS NULL THEN CRC32(CONCAT(`{pk_col}`, '|', `sync_version`)) ELSE 0 END), 0) AS active_xor_crc, "
        f"COALESCE(BIT_XOR(CASE WHEN `deleted_at` IS NOT NULL THEN CRC32(CONCAT(`{pk_col}`, '|', `sync_version`)) ELSE 0 END), 0) AS deleted_xor_crc "
        f"FROM `{table_name}` GROUP BY bucket_id"
    )
    rows = _exec_query_rows(conn_mgr, sql)
    result: Dict[int, HashFingerprint] = {}
    for row in rows:
        if not row or len(row) < 6:
            continue
        bid = int(row[0] or 0)
        result[bid] = (
            int(row[1] or 0),
            int(row[2] or 0),
            int(row[3] or 0),
            int(row[4] or 0),
            int(row[5] or 0),
        )
    return result


def fetch_cloud_bucket_metadata(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
    bucket_count: int,
    diff_buckets: Sequence[int],
) -> List[Dict[str, Any]]:
    """L3-a：仅拉取存在哈希差异分块的轻量元数据行 (pk, sync_version, updated_at, deleted_at)。"""
    if not diff_buckets:
        return []
    cols = [pk_col, "sync_version", "updated_at", "deleted_at"]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    out: List[Dict[str, Any]] = []
    # 分片避免过多桶 IN 条件，每批 16 个桶
    for start in range(0, len(diff_buckets), 16):
        chunk = [int(b) for b in diff_buckets[start : start + 16]]
        placeholders = ", ".join(["%s"] * len(chunk))
        sql = (
            f"SELECT {col_sql} FROM `{table_name}` "
            f"WHERE MOD(CRC32(`{pk_col}`), %s) IN ({placeholders})"
        )
        raw_rows = _exec_query_rows(conn_mgr, sql, (int(bucket_count), *chunk))
        for raw in raw_rows:
            out.append({cols[idx]: raw[idx] for idx in range(len(cols))})
    return out


def fetch_cloud_rows_by_pks(
    conn_mgr: Any,
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    pks: Sequence[str],
    available_cols: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """L3-b：仅按精确差异主键集合 IN (...) 分片拉取完整业务行。"""
    unique_pks = sorted({str(pk).strip() for pk in pks if str(pk or "").strip()})
    if not unique_pks:
        return []
    cols = push_engine._build_select_columns(profile_id, table_name)
    if available_cols:
        cols = [c for c in cols if c in available_cols]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    collected: List[Dict[str, Any]] = []
    for start in range(0, len(unique_pks), _FETCH_CHUNK_SIZE):
        chunk = unique_pks[start : start + _FETCH_CHUNK_SIZE]
        placeholders = ", ".join(["%s"] * len(chunk))
        sql = f"SELECT {col_sql} FROM `{table_name}` WHERE `{pk_col}` IN ({placeholders})"
        raw_rows = _exec_query_rows(conn_mgr, sql, tuple(chunk))
        for raw in raw_rows:
            collected.append({cols[idx]: raw[idx] for idx in range(len(cols))})
    return collected


def _load_table_baselines(
    conn: sqlite3.Connection,
    db_target: str,
    table_name: str,
) -> Dict[str, Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT entity_id, remote_sync_version, remote_updated_at, is_deleted
        FROM cloud_sync_entity_versions
        WHERE db_target = ? AND table_name = ?
        """,
        (db_target, table_name),
    ).fetchall()
    result: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        eid = str(r[0] or "").strip()
        if eid:
            result[eid] = {
                "remote_sync_version": max(1, int(r[1] or 1)),
                "remote_updated_at": str(r[2] or ""),
                "is_deleted": bool(r[3]),
            }
    return result


def diff_table_with_chunked_hash(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
    cloud_fp: HashFingerprint,
    baselines: Mapping[str, Mapping[str, Any]],
    prod_active_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """对单张表执行 L1 表级哈希 -> L2 分块哈希 -> L3 差异分块元数据定位，返回精确差异主键分类。"""
    local_fp = compute_local_table_fingerprint(baselines)
    baseline_active_ids = {eid for eid, info in baselines.items() if not info.get("is_deleted")}
    local_matches_prod = prod_active_ids is None or (prod_active_ids == baseline_active_ids)

    # L1 快速一致剪枝
    if cloud_fp == local_fp and local_matches_prod:
        return {
            "matched": True,
            "compare_method": "table_hash",
            "cloud_active_rows": cloud_fp[0],
            "cloud_deleted_rows": cloud_fp[1],
            "local_active_rows": len(prod_active_ids) if prod_active_ids is not None else local_fp[0],
            "buckets_scanned": 0,
            "diff_buckets": 0,
            "meta_rows_scanned": 0,
            "cloud_only_ids": [],
            "local_only_ids": [],
            "version_drift_ids": [],
            "unpropagated_delete_ids": [],
        }

    # L2 分块哈希定位
    est_rows = max(cloud_fp[0] + cloud_fp[1], local_fp[0] + local_fp[1], len(prod_active_ids or ()))
    bucket_count = compute_bucket_count(est_rows)
    if bucket_count == 1:
        diff_buckets = [0]
        buckets_scanned = 1
    else:
        cloud_buckets = probe_cloud_bucket_fingerprints(
            conn_mgr, table_name=table_name, pk_col=pk_col, bucket_count=bucket_count
        )
        local_buckets = compute_local_bucket_fingerprints(baselines, bucket_count)
        prod_dirty_buckets: Set[int] = set()
        if prod_active_ids is not None:
            for dirty_id in prod_active_ids ^ baseline_active_ids:
                prod_dirty_buckets.add(crc32_u32(dirty_id) % bucket_count)
        all_bids = set(cloud_buckets.keys()) | set(local_buckets.keys()) | prod_dirty_buckets
        diff_buckets = sorted(
            bid
            for bid in all_bids
            if bid in prod_dirty_buckets
            or cloud_buckets.get(bid, _ZERO_FINGERPRINT) != local_buckets.get(bid, _ZERO_FINGERPRINT)
        )
        buckets_scanned = bucket_count

    # L3-a 仅拉取差异分块的轻量元数据
    meta_rows = fetch_cloud_bucket_metadata(
        conn_mgr,
        table_name=table_name,
        pk_col=pk_col,
        bucket_count=bucket_count,
        diff_buckets=diff_buckets,
    )
    diff_bucket_set = set(diff_buckets)
    cloud_meta_by_id: Dict[str, Dict[str, Any]] = {}
    for row in meta_rows:
        eid = str(row.get(pk_col) or "").strip()
        if eid:
            cloud_meta_by_id[eid] = row

    cloud_only_ids: List[str] = []
    local_only_ids: List[str] = []
    version_drift_ids: List[str] = []
    unpropagated_delete_ids: List[str] = []

    for eid, row in cloud_meta_by_id.items():
        sync_ver = max(1, int(row.get("sync_version") or 1))
        is_del = local_applier._is_row_deleted(row)
        base = baselines.get(eid)
        in_prod = (eid in prod_active_ids) if prod_active_ids is not None else (base is not None and not base.get("is_deleted"))

        if is_del:
            if (base is not None and not base.get("is_deleted")) or in_prod:
                unpropagated_delete_ids.append(eid)
            continue

        if not in_prod or base is None or base.get("is_deleted"):
            cloud_only_ids.append(eid)
            continue

        local_ver = max(1, int(base.get("remote_sync_version") or 1))
        if sync_ver != local_ver:
            version_drift_ids.append(eid)

    # 识别本地存在但云端缺失（仅在差异分块内遍历）
    local_active_check = prod_active_ids if prod_active_ids is not None else baseline_active_ids
    for eid in local_active_check:
        if (crc32_u32(eid) % bucket_count) not in diff_bucket_set:
            continue
        c_row = cloud_meta_by_id.get(eid)
        if c_row is None:
            local_only_ids.append(eid)

    cloud_only_ids.sort()
    local_only_ids.sort()
    version_drift_ids.sort()
    unpropagated_delete_ids.sort()
    has_diff = bool(cloud_only_ids or local_only_ids or version_drift_ids or unpropagated_delete_ids)

    return {
        "matched": not has_diff,
        "compare_method": "bucket_hash",
        "cloud_active_rows": cloud_fp[0],
        "cloud_deleted_rows": cloud_fp[1],
        "local_active_rows": len(prod_active_ids) if prod_active_ids is not None else local_fp[0],
        "buckets_scanned": buckets_scanned,
        "diff_buckets": len(diff_buckets),
        "meta_rows_scanned": len(meta_rows),
        "cloud_only_ids": cloud_only_ids,
        "local_only_ids": local_only_ids,
        "version_drift_ids": version_drift_ids,
        "unpropagated_delete_ids": unpropagated_delete_ids,
    }


def compare_cloud_with_local_by_hash(
    profile_id: str,
    *,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    max_batches_per_conn: int = 200,
    max_conn_seconds: int = 180,
) -> Dict[str, Any]:
    """分层哈希对比入口：替代全量影子拉取，仅将哈希不一致的分块差异行按需拉回影子库比对。"""
    pid = str(profile_id or "").strip().lower()
    get_tables_for_profile(pid)
    started_mono = time.monotonic()

    prod_strain_db, prod_seq_db = local_applier.resolve_target_db_paths(
        "production",
        strain_db_path=strain_db_path,
        sequences_db_path=sequences_db_path,
    )
    shadow_strain_db, shadow_seq_db = local_applier.resolve_target_db_paths("shadow")
    local_applier.ensure_local_biobank_schema(prod_strain_db, prod_seq_db)
    outbox_store.ensure_outbox_schema(prod_strain_db)

    table_list = list(push_engine._PUSH_ORDER_BY_PROFILE[pid])
    total_tables = len(table_list)
    pull_engine._emit_pull_progress(
        progress_callback,
        profile_id=pid,
        target_mode="shadow",
        stage="scanning",
        total_tables=total_tables,
        started_monotonic=started_mono,
    )

    effective, password, pymysql_mod, err_res = pull_engine._resolve_read_connection_deps(
        pid, config_service, connection_factory
    )
    if err_res is not None:
        err_res["target_mode"] = "shadow"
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

    prod_extracted = row_mapper.extract_local_rows_for_target(
        pid, strain_db_path=prod_strain_db, sequences_db_path=prod_seq_db
    )

    hash_matched_tables: List[str] = []
    diff_tables: List[str] = []
    missing_tables: List[str] = []
    buckets_scanned_total = 0
    diff_buckets_total = 0
    fetched_rows_total = 0
    deleted_rows_total = 0
    skipped_rows_total = 0
    comparison_tables: Dict[str, Dict[str, Any]] = {}
    table_breakdown: Dict[str, Dict[str, Any]] = {}
    all_matched = True
    server_upper_bound = ""

    try:
        server_upper_bound = pull_engine._fetch_server_upper_bound(conn_mgr)
        cloud_fps, missing_tables, columns_by_table = probe_cloud_table_fingerprints(
            conn_mgr, pid, table_list
        )
        if cloud_fps is None:
            # 极端不支持 BIT_XOR/CRC32 的环境优雅降级
            fallback_res = pull_engine.pull_cloud_to_local(
                pid,
                target_mode="shadow",
                strain_db_path=shadow_strain_db,
                sequences_db_path=shadow_seq_db,
                config_service=config_service,
                connection_factory=connection_factory,
                progress_callback=progress_callback,
            )
            if fallback_res.get("ok"):
                fallback_res["shadow_comparison"] = local_applier.compare_shadow_with_local(
                    pid,
                    shadow_strain_db=shadow_strain_db,
                    shadow_sequences_db=shadow_seq_db,
                    prod_strain_db=prod_strain_db,
                    prod_sequences_db=prod_seq_db,
                )
            return fallback_res

        missing_set = set(missing_tables)
        with closing(sqlite3.connect(prod_strain_db)) as prod_conn:
            prod_conn.row_factory = sqlite3.Row
            shadow_ready = False

            for idx, tbl in enumerate(table_list):
                pk_col = str(SYNC_TABLE_REGISTRY[(pid, tbl)]["pk_col"])
                prod_rows = prod_extracted.get(tbl) or []
                prod_active_ids = {str(r.get(pk_col) or "").strip() for r in prod_rows if str(r.get(pk_col) or "").strip()}

                if tbl in missing_set:
                    tbl_matched = len(prod_active_ids) == 0
                    if not tbl_matched:
                        all_matched = False
                        diff_tables.append(tbl)
                    comparison_tables[tbl] = {
                        "shadow_count": 0,
                        "prod_count": len(prod_active_ids),
                        "matched": tbl_matched,
                        "compare_method": "missing_remote_table",
                        "fetched_rows": 0,
                        "missing_remote_table": True,
                    }
                    table_breakdown[tbl] = {"pulled": 0, "deleted": 0, "missing_remote_table": True}
                    continue

                pull_engine._emit_pull_progress(
                    progress_callback,
                    profile_id=pid,
                    target_mode="shadow",
                    stage="pulling",
                    current_table=tbl,
                    completed_tables=idx,
                    total_tables=total_tables,
                    pulled_count=fetched_rows_total,
                    deleted_count=deleted_rows_total,
                    started_monotonic=started_mono,
                )

                baselines = _load_table_baselines(prod_conn, pid, tbl)
                cloud_fp = cloud_fps.get(tbl, _ZERO_FINGERPRINT)
                diff_info = diff_table_with_chunked_hash(
                    conn_mgr,
                    table_name=tbl,
                    pk_col=pk_col,
                    cloud_fp=cloud_fp,
                    baselines=baselines,
                    prod_active_ids=prod_active_ids,
                )
                buckets_scanned_total += int(diff_info["buckets_scanned"])
                diff_buckets_total += int(diff_info["diff_buckets"])

                fetched_this_table = 0
                deleted_this_table = 0
                if diff_info["matched"]:
                    hash_matched_tables.append(tbl)
                    skipped_rows_total += int(diff_info["cloud_active_rows"])
                else:
                    all_matched = False
                    diff_tables.append(tbl)
                    fetch_ids = sorted(
                        set(diff_info["cloud_only_ids"])
                        | set(diff_info["version_drift_ids"])
                        | set(diff_info["unpropagated_delete_ids"])
                    )
                    if fetch_ids:
                        avail_cols = columns_by_table.get(tbl)
                        diff_rows = fetch_cloud_rows_by_pks(
                            conn_mgr,
                            profile_id=pid,
                            table_name=tbl,
                            pk_col=pk_col,
                            pks=fetch_ids,
                            available_cols=(avail_cols if avail_cols else None),
                        )
                        fetched_this_table = len(diff_rows)
                        fetched_rows_total += fetched_this_table
                        if diff_rows:
                            if not shadow_ready:
                                local_applier.ensure_local_biobank_schema(shadow_strain_db, shadow_seq_db)
                                shadow_ready = True
                            with closing(sqlite3.connect(shadow_strain_db)) as s_conn, closing(
                                sqlite3.connect(shadow_seq_db)
                            ) as q_conn:
                                apply_res = local_applier.apply_pulled_page_in_tx(
                                    s_conn, q_conn, db_target=pid, table_name=tbl, rows=diff_rows
                                )
                                q_conn.commit()
                                s_conn.commit()
                                deleted_this_table = int(apply_res.get("deleted") or 0)
                                deleted_rows_total += deleted_this_table
                    skipped_rows_total += max(0, int(diff_info["cloud_active_rows"]) - fetched_this_table)

                comparison_tables[tbl] = {
                    "shadow_count": int(diff_info["cloud_active_rows"]),
                    "prod_count": int(diff_info["local_active_rows"]),
                    "matched": bool(diff_info["matched"]),
                    "compare_method": str(diff_info["compare_method"]),
                    "buckets_scanned": int(diff_info["buckets_scanned"]),
                    "diff_buckets": int(diff_info["diff_buckets"]),
                    "fetched_rows": fetched_this_table,
                    "cloud_only_ids": diff_info["cloud_only_ids"],
                    "local_only_ids": diff_info["local_only_ids"],
                    "version_drift_ids": diff_info["version_drift_ids"],
                    "unpropagated_delete_ids": diff_info["unpropagated_delete_ids"],
                }
                table_breakdown[tbl] = {
                    "pulled": fetched_this_table,
                    "deleted": deleted_this_table,
                    "skipped": bool(diff_info["matched"]),
                    "compare_method": str(diff_info["compare_method"]),
                }
    except Exception as exc:
        logger.warning("云端分层哈希对比失败 (%s): %s", pid, exc)
        pull_engine._emit_pull_progress(
            progress_callback,
            profile_id=pid,
            target_mode="shadow",
            stage="error",
            total_tables=total_tables,
            pulled_count=fetched_rows_total,
            deleted_count=deleted_rows_total,
            started_monotonic=started_mono,
        )
        return {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "target_mode": "shadow",
            "compare_mode": "hash_chunked",
            "error_code": "hash_compare_failed",
            "error": str(exc),
        }
    finally:
        conn_mgr.close()

    pull_engine._emit_pull_progress(
        progress_callback,
        profile_id=pid,
        target_mode="shadow",
        stage="done",
        completed_tables=total_tables,
        total_tables=total_tables,
        pulled_count=fetched_rows_total,
        deleted_count=deleted_rows_total,
        started_monotonic=started_mono,
    )

    elapsed = round(max(0.0, time.monotonic() - started_mono), 2)
    return {
        "success": True,
        "ok": True,
        "profile_id": pid,
        "target_mode": "shadow",
        "compare_mode": "hash_chunked",
        "upper_bound_ts": server_upper_bound,
        "pulled_count": fetched_rows_total,
        "deleted_count": deleted_rows_total,
        "reconnect_count": conn_mgr.reconnect_count,
        "elapsed_sec": elapsed,
        "missing_tables": missing_tables,
        "skipped_tables": hash_matched_tables,
        "table_breakdown": table_breakdown,
        "hash_stats": {
            "hash_matched_tables": hash_matched_tables,
            "diff_tables": diff_tables,
            "buckets_scanned": buckets_scanned_total,
            "diff_buckets": diff_buckets_total,
            "fetched_rows": fetched_rows_total,
            "skipped_rows": skipped_rows_total,
        },
        "shadow_comparison": {
            "matched": all_matched,
            "compare_mode": "hash_chunked",
            "tables": comparison_tables,
        },
    }


__all__ = [
    "compare_cloud_with_local_by_hash",
    "compute_bucket_count",
    "compute_local_bucket_fingerprints",
    "compute_local_table_fingerprint",
    "crc32_u32",
    "diff_table_with_chunked_hash",
    "fetch_cloud_bucket_metadata",
    "fetch_cloud_rows_by_pks",
    "probe_cloud_bucket_fingerprints",
    "probe_cloud_table_fingerprints",
]
