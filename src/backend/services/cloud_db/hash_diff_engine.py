# -*- coding: utf-8 -*-
"""
TiDB Cloud 三级索引驱动对比与按需分块拉取引擎 (hash_diff_engine)。

全程遵循 TiDB Serverless 索引扫描最优原则（杜绝 MOD(CRC32(pk)) 全表扫，极省 RU 与流量）：
- L0 索引水位快筛：单条 UNION ALL 查询每表 `(ORDER BY updated_at DESC LIMIT 1)` + `COUNT(*)`；
  与本地核验水位、行数、版本基线及生产主键集 4 项完全一致的表直接 0 扫描跳过；
- L1 时间索引增量窗口：水位推进且行数非减时，走 `WHERE updated_at >= last_ts` 索引范围扫描，
  仅读取近期变动行并校验计数闭环（无历史漏删即秒出精确差异，0 全表扫）；
- L2/L3 主键有序区间 Range Scan（无 64 桶上限）：兜底全量对账先以表级聚合指纹剪枝，
  不一致时按已排序本地主键分位递归切分为连续区间 `[low, high)`（最多 3 层，支持千万行），
  L3 严格执行 `WHERE pk >= low AND pk < high` 主键 Range Scan，仅拉取差异叶子区间并按差异主键 IN 拉回完整行。
"""

from __future__ import annotations

import logging
import sqlite3
import time
import zlib
from bisect import bisect_right
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db import local_applier, outbox_store, pull_engine, push_engine, row_mapper
from src.backend.services.cloud_db.schema_registry import SYNC_TABLE_REGISTRY, get_tables_for_profile
from src.backend.services.cloud_db_config_service import CloudDbConfigService

logger = logging.getLogger(__name__)

HashFingerprint = Tuple[int, int, int, int, int]
PkRange = Tuple[Optional[str], Optional[str]]

_ZERO_FINGERPRINT: HashFingerprint = (0, 0, 0, 0, 0)
_LEAF_RANGE_ROWS = 400
_MAX_FANOUT = 32
_MAX_RECURSION_DEPTH = 3
_INCREMENTAL_LIMIT = 1000
_FETCH_CHUNK_SIZE = 100


def crc32_u32(text: str) -> int:
    """与 TiDB/MySQL CRC32(UTF-8) 逐位一致的无符号 32 位校验值。"""
    return zlib.crc32(text.encode("utf-8")) & 0xFFFFFFFF


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _shift_ts_seconds(ts_text: str, delta_sec: int) -> str:
    cleaned = str(ts_text or "").strip().replace("T", " ").rstrip("Z")
    if not cleaned:
        return ""
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(cleaned[:26], fmt) + timedelta(seconds=delta_sec)
            return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        except ValueError:
            continue
    return cleaned


def compute_local_table_fingerprint(
    baselines: Mapping[str, Mapping[str, Any]],
) -> HashFingerprint:
    """基于本地 cloud_sync_entity_versions 计算与 TiDB 聚合 SQL 逐位一致的五元组指纹。"""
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


def _compute_local_range_fingerprints(
    baselines: Mapping[str, Mapping[str, Any]],
    pks_in_scope: Sequence[str],
    splits: Sequence[str],
) -> Dict[int, HashFingerprint]:
    buckets: Dict[int, List[int]] = {}
    for eid in pks_in_scope:
        info = baselines.get(eid)
        if info is None:
            continue
        rid = bisect_right(splits, eid)
        acc = buckets.get(rid)
        if acc is None:
            acc = [0, 0, 0, 0, 0]
            buckets[rid] = acc
        ver = max(1, int(info.get("remote_sync_version") or 1))
        crc = crc32_u32(f"{eid}|{ver}")
        if info.get("is_deleted"):
            acc[1] += 1
            acc[4] ^= crc
        else:
            acc[0] += 1
            acc[2] += ver
            acc[3] ^= crc
    return {rid: (v[0], v[1], v[2], v[3], v[4]) for rid, v in buckets.items()}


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


def _query_watermarks_union(
    conn_mgr: Any,
    tables: Sequence[str],
) -> Tuple[Dict[str, Tuple[str, int]], str]:
    parts = [
        f"SELECT '{tbl}' AS table_name, "
        f"(SELECT `updated_at` FROM `{tbl}` ORDER BY `updated_at` DESC LIMIT 1) AS max_updated_at, "
        f"(SELECT COUNT(*) FROM `{tbl}`) AS total_cnt, "
        "UTC_TIMESTAMP(6) AS server_now"
        for tbl in tables
    ]
    rows = _exec_query_rows(conn_mgr, " UNION ALL ".join(parts))
    watermarks: Dict[str, Tuple[str, int]] = {}
    server_now = ""
    for row in rows:
        if not row or len(row) < 3:
            continue
        tname = str(row[0] or "")
        max_ts = local_applier.format_remote_ts(row[1]) if row[1] is not None else ""
        total_cnt = int(row[2] or 0)
        if not server_now and len(row) >= 4 and row[3] is not None:
            server_now = local_applier.format_remote_ts(row[3])
        if tname:
            watermarks[tname] = (max_ts, total_cnt)
    return watermarks, server_now


def fetch_cloud_columns_for_tables(
    conn_mgr: Any,
    table_names: Sequence[str],
) -> Dict[str, Set[str]]:
    """仅当需要按主键拉取完整业务行时，按需查询差异表列清单（避免 L0 空查 information_schema）。"""
    unique_tables = sorted({str(t).strip() for t in table_names if str(t or "").strip()})
    if not unique_tables:
        return {}
    try:
        placeholders = ", ".join(["%s"] * len(unique_tables))
        sql = (
            "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS "
            f"WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ({placeholders})"
        )
        col_rows = _exec_query_rows(conn_mgr, sql, tuple(unique_tables))
        columns_by_table: Dict[str, Set[str]] = {}
        for row in col_rows:
            if row and len(row) >= 2 and row[0] and row[1]:
                columns_by_table.setdefault(str(row[0]), set()).add(str(row[1]))
        return columns_by_table
    except Exception as exc:
        logger.debug("按需查询云端差异表列清单失败，回退默认列集: %s", exc)
        return {}


def probe_cloud_watermarks(
    conn_mgr: Any,
    table_list: Sequence[str],
    *,
    optimistic_all_exist: bool = False,
) -> Tuple[Optional[Dict[str, Tuple[str, int]]], List[str], str]:
    """L0：索引水位快筛（已有水位时直接 1 次 UNION ALL RTT，否则先 SHOW TABLES 再 UNION ALL）。"""
    if not table_list:
        return {}, [], ""
    if optimistic_all_exist:
        try:
            watermarks, server_now = _query_watermarks_union(conn_mgr, table_list)
            return watermarks, [], server_now
        except Exception as exc:
            logger.debug("L0 单次快筛遇到表结构变更或异常，回退 SHOW TABLES 探查: %s", exc)
    try:
        tbl_rows = _exec_query_rows(conn_mgr, "SHOW TABLES")
        existing = {str(row[0]) for row in tbl_rows if row and row[0]}
        missing = [t for t in table_list if t not in existing]
        present = [t for t in table_list if t in existing]
        if not present:
            return {}, missing, ""
        watermarks, server_now = _query_watermarks_union(conn_mgr, present)
        return watermarks, missing, server_now
    except Exception as exc:
        logger.debug("L0 云端索引水位快筛不可用，回退常规流程: %s", exc)
        return None, [], ""


def probe_cloud_table_fingerprints_subset(
    conn_mgr: Any,
    profile_id: str,
    tables: Sequence[str],
) -> Optional[Dict[str, HashFingerprint]]:
    """仅对未通过 L0/L1 解决的表执行 1 条 UNION ALL 表级五元组聚合指纹。"""
    if not tables:
        return {}
    try:
        parts: List[str] = []
        for tbl in tables:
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
        return fingerprints
    except Exception as exc:
        logger.debug("表级聚合哈希查询不可用 (%s): %s", profile_id, exc)
        return None


def _build_pk_range_where(pk_col: str, low_pk: Optional[str], high_pk: Optional[str]) -> Tuple[str, List[Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if low_pk is not None:
        clauses.append(f"`{pk_col}` >= %s")
        params.append(low_pk)
    if high_pk is not None:
        clauses.append(f"`{pk_col}` < %s")
        params.append(high_pk)
    if not clauses:
        return "", []
    return f" WHERE {' AND '.join(clauses)}", params


def probe_cloud_pk_range_fingerprints(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
    splits: Sequence[str],
    low_pk: Optional[str] = None,
    high_pk: Optional[str] = None,
) -> Dict[int, HashFingerprint]:
    """L2：按有序主键切分点执行单条聚合（子层递归带主键 Range Scan 过滤）。"""
    when_clauses = [f"WHEN `{pk_col}` < %s THEN {idx}" for idx in range(len(splits))]
    case_sql = f"CASE {' '.join(when_clauses)} ELSE {len(splits)} END AS range_id"
    where_sql, where_params = _build_pk_range_where(pk_col, low_pk, high_pk)
    sql = (
        f"SELECT {case_sql}, "
        "COALESCE(SUM(CASE WHEN `deleted_at` IS NULL THEN 1 ELSE 0 END), 0) AS active_cnt, "
        "COALESCE(SUM(CASE WHEN `deleted_at` IS NOT NULL THEN 1 ELSE 0 END), 0) AS deleted_cnt, "
        "COALESCE(SUM(CASE WHEN `deleted_at` IS NULL THEN `sync_version` ELSE 0 END), 0) AS active_ver_sum, "
        f"COALESCE(BIT_XOR(CASE WHEN `deleted_at` IS NULL THEN CRC32(CONCAT(`{pk_col}`, '|', `sync_version`)) ELSE 0 END), 0) AS active_xor_crc, "
        f"COALESCE(BIT_XOR(CASE WHEN `deleted_at` IS NOT NULL THEN CRC32(CONCAT(`{pk_col}`, '|', `sync_version`)) ELSE 0 END), 0) AS deleted_xor_crc "
        f"FROM `{table_name}`{where_sql} GROUP BY range_id"
    )
    params = tuple(list(splits) + where_params)
    rows = _exec_query_rows(conn_mgr, sql, params)
    result: Dict[int, HashFingerprint] = {}
    for row in rows:
        if not row or len(row) < 6:
            continue
        rid = int(row[0] or 0)
        result[rid] = (
            int(row[1] or 0),
            int(row[2] or 0),
            int(row[3] or 0),
            int(row[4] or 0),
            int(row[5] or 0),
        )
    return result


def fetch_cloud_pk_range_metadata(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
    pk_ranges: Sequence[PkRange],
) -> List[Dict[str, Any]]:
    """L3-a：对每个差异叶子区间执行纯主键 Range Scan，仅拉取轻量元数据列。"""
    cols = [pk_col, "sync_version", "updated_at", "deleted_at"]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    out: List[Dict[str, Any]] = []
    for low_pk, high_pk in pk_ranges:
        where_sql, params = _build_pk_range_where(pk_col, low_pk, high_pk)
        sql = f"SELECT {col_sql} FROM `{table_name}`{where_sql}"
        raw_rows = _exec_query_rows(conn_mgr, sql, tuple(params))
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


def _watermark_matches_l0(
    saved_wm: Optional[Mapping[str, Any]],
    cloud_max_ts: str,
    cloud_total_cnt: int,
    local_fp: HashFingerprint,
    local_matches_prod: bool,
) -> bool:
    """判定表级 L0 索引水位快筛是否严格命中。"""
    if not local_matches_prod:
        return False
    if cloud_total_cnt == 0 and local_fp == _ZERO_FINGERPRINT:
        return True
    if not saved_wm:
        return False
    saved_fp = saved_wm.get("fingerprint")
    if not isinstance(saved_fp, list) or len(saved_fp) != 5:
        return False
    if tuple(int(x) for x in saved_fp) != local_fp:
        return False
    if int(saved_wm.get("total_cnt") or 0) != cloud_total_cnt:
        return False
    return str(saved_wm.get("max_updated_at") or "") == cloud_max_ts


def _try_l1_incremental_window(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
    saved_wm: Optional[Mapping[str, Any]],
    cloud_max_ts: str,
    cloud_total_cnt: int,
    local_fp: HashFingerprint,
    baselines: Mapping[str, Mapping[str, Any]],
    prod_active_ids: Optional[Set[str]],
    local_matches_prod: bool,
) -> Optional[Dict[str, Any]]:
    """L1：水位推进且行数非减时，走 WHERE updated_at >= since 索引范围扫描只读变动行。"""
    if not saved_wm or not local_matches_prod:
        return None
    saved_fp = saved_wm.get("fingerprint")
    if not isinstance(saved_fp, list) or len(saved_fp) != 5 or tuple(int(x) for x in saved_fp) != local_fp:
        return None
    saved_ts = str(saved_wm.get("max_updated_at") or "").strip()
    saved_total = int(saved_wm.get("total_cnt") or 0)
    if not saved_ts or not cloud_max_ts or cloud_max_ts <= saved_ts or cloud_total_cnt < saved_total:
        return None

    # 安全前移 1 秒（若推进幅度大于 1 秒则取大于 saved_ts 的下界避免重读大量同秒历史行）
    query_since = _shift_ts_seconds(saved_ts, 1)
    if query_since > cloud_max_ts:
        query_since = saved_ts

    cols = [pk_col, "sync_version", "updated_at", "deleted_at"]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    sql = (
        f"SELECT {col_sql} FROM `{table_name}` "
        "WHERE `updated_at` >= %s ORDER BY `updated_at` ASC LIMIT %s"
    )
    raw_rows = _exec_query_rows(conn_mgr, sql, (query_since, _INCREMENTAL_LIMIT + 1))
    if len(raw_rows) > _INCREMENTAL_LIMIT:
        return None

    cloud_only_ids: List[str] = []
    version_drift_ids: List[str] = []
    unpropagated_delete_ids: List[str] = []
    new_total_pks = 0
    active_delta = 0
    deleted_delta = 0

    for raw in raw_rows:
        row = {cols[idx]: raw[idx] for idx in range(len(cols))}
        eid = str(row.get(pk_col) or "").strip()
        if not eid:
            continue
        sync_ver = max(1, int(row.get("sync_version") or 1))
        is_del = local_applier._is_row_deleted(row)
        base = baselines.get(eid)

        if base is None:
            new_total_pks += 1
            if is_del:
                deleted_delta += 1
            else:
                active_delta += 1
                cloud_only_ids.append(eid)
            continue

        was_del = bool(base.get("is_deleted"))
        if is_del:
            if not was_del:
                active_delta -= 1
                deleted_delta += 1
                unpropagated_delete_ids.append(eid)
            continue

        if was_del:
            active_delta += 1
            deleted_delta -= 1
            cloud_only_ids.append(eid)
            continue

        local_ver = max(1, int(base.get("remote_sync_version") or 1))
        if sync_ver != local_ver:
            version_drift_ids.append(eid)

    # 严格闭环校验：新发现主键增量必须恰好等于云端总行数差值，否则回退 L2 全量有序区间防漏
    if saved_total + new_total_pks != cloud_total_cnt:
        return None

    cloud_only_ids.sort()
    version_drift_ids.sort()
    unpropagated_delete_ids.sort()
    has_diff = bool(cloud_only_ids or version_drift_ids or unpropagated_delete_ids)
    est_cloud_active = max(0, int(saved_wm.get("active_cnt") or local_fp[0]) + active_delta)
    est_cloud_deleted = max(0, int(saved_wm.get("deleted_cnt") or local_fp[1]) + deleted_delta)
    return {
        "matched": not has_diff,
        "compare_method": "incremental_window",
        "cloud_active_rows": est_cloud_active,
        "cloud_deleted_rows": est_cloud_deleted,
        "local_active_rows": len(prod_active_ids) if prod_active_ids is not None else local_fp[0],
        "buckets_scanned": 1,
        "diff_buckets": 1 if has_diff else 0,
        "meta_rows_scanned": len(raw_rows),
        "cloud_only_ids": cloud_only_ids,
        "local_only_ids": [],
        "version_drift_ids": version_drift_ids,
        "unpropagated_delete_ids": unpropagated_delete_ids,
    }


def _collect_diff_leaf_pk_ranges(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
    sorted_pks: Sequence[str],
    baselines: Mapping[str, Mapping[str, Any]],
    dirty_ids: Set[str],
    low_pk: Optional[str],
    high_pk: Optional[str],
    cloud_est_rows: int,
    depth: int,
    stats: Dict[str, int],
) -> List[PkRange]:
    """L2：递归按有序主键分位切分，仅定位差异子区间（支持千万级无 64 桶硬上限）。"""
    local_cnt = len(sorted_pks)
    max_rows = max(local_cnt, cloud_est_rows)
    if max_rows <= _LEAF_RANGE_ROWS or depth >= _MAX_RECURSION_DEPTH or local_cnt < 4:
        return [(low_pk, high_pk)]

    fanout = min(_MAX_FANOUT, max(4, (max_rows + _LEAF_RANGE_ROWS - 1) // _LEAF_RANGE_ROWS))
    fanout = min(fanout, local_cnt)
    step = local_cnt / fanout
    splits: List[str] = []
    for idx in range(1, fanout):
        cand = sorted_pks[min(local_cnt - 1, int(idx * step))]
        if not splits or cand > splits[-1]:
            splits.append(cand)
    if not splits:
        return [(low_pk, high_pk)]

    cloud_ranges = probe_cloud_pk_range_fingerprints(
        conn_mgr,
        table_name=table_name,
        pk_col=pk_col,
        splits=splits,
        low_pk=low_pk,
        high_pk=high_pk,
    )
    local_ranges = _compute_local_range_fingerprints(baselines, sorted_pks, splits)
    dirty_range_ids = {bisect_right(splits, eid) for eid in dirty_ids}
    num_children = len(splits) + 1
    stats["buckets_scanned"] += num_children

    # 按切分点把 sorted_pks 划给子区间
    child_pks: List[List[str]] = [[] for _ in range(num_children)]
    for eid in sorted_pks:
        child_pks[bisect_right(splits, eid)].append(eid)

    leaf_ranges: List[PkRange] = []
    for rid in range(num_children):
        c_fp = cloud_ranges.get(rid, _ZERO_FINGERPRINT)
        l_fp = local_ranges.get(rid, _ZERO_FINGERPRINT)
        if c_fp == l_fp and rid not in dirty_range_ids:
            continue
        stats["diff_buckets"] += 1
        c_low = low_pk if rid == 0 else splits[rid - 1]
        c_high = high_pk if rid == num_children - 1 else splits[rid]
        c_dirty = {eid for eid in dirty_ids if bisect_right(splits, eid) == rid}
        leaf_ranges.extend(
            _collect_diff_leaf_pk_ranges(
                conn_mgr,
                table_name=table_name,
                pk_col=pk_col,
                sorted_pks=child_pks[rid],
                baselines=baselines,
                dirty_ids=c_dirty,
                low_pk=c_low,
                high_pk=c_high,
                cloud_est_rows=c_fp[0] + c_fp[1],
                depth=depth + 1,
                stats=stats,
            )
        )
    return leaf_ranges


def _in_any_pk_range(eid: str, ranges: Sequence[PkRange]) -> bool:
    for low_pk, high_pk in ranges:
        if low_pk is not None and eid < low_pk:
            continue
        if high_pk is not None and eid >= high_pk:
            continue
        return True
    return False


def diff_table_with_pk_ranges(
    conn_mgr: Any,
    *,
    table_name: str,
    pk_col: str,
    cloud_fp: HashFingerprint,
    baselines: Mapping[str, Mapping[str, Any]],
    prod_active_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """L2/L3：表级哈希剪枝 -> 有序主键区间递归定位 -> 纯主键 Range Scan 拉取差异元数据。"""
    local_fp = compute_local_table_fingerprint(baselines)
    baseline_active_ids = {eid for eid, info in baselines.items() if not info.get("is_deleted")}
    dirty_ids = (prod_active_ids ^ baseline_active_ids) if prod_active_ids is not None else set()

    if cloud_fp == local_fp and not dirty_ids:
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

    all_local_pks = sorted(set(baselines.keys()) | set(prod_active_ids or ()))
    range_stats = {"buckets_scanned": 0, "diff_buckets": 0}
    leaf_ranges = _collect_diff_leaf_pk_ranges(
        conn_mgr,
        table_name=table_name,
        pk_col=pk_col,
        sorted_pks=all_local_pks,
        baselines=baselines,
        dirty_ids=dirty_ids,
        low_pk=None,
        high_pk=None,
        cloud_est_rows=cloud_fp[0] + cloud_fp[1],
        depth=0,
        stats=range_stats,
    )

    meta_rows = fetch_cloud_pk_range_metadata(
        conn_mgr, table_name=table_name, pk_col=pk_col, pk_ranges=leaf_ranges
    )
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

    local_active_check = prod_active_ids if prod_active_ids is not None else baseline_active_ids
    for eid in local_active_check:
        if not _in_any_pk_range(eid, leaf_ranges):
            continue
        if eid not in cloud_meta_by_id:
            local_only_ids.append(eid)

    cloud_only_ids.sort()
    local_only_ids.sort()
    version_drift_ids.sort()
    unpropagated_delete_ids.sort()
    has_diff = bool(cloud_only_ids or local_only_ids or version_drift_ids or unpropagated_delete_ids)

    return {
        "matched": not has_diff,
        "compare_method": "pk_range_hash",
        "cloud_active_rows": cloud_fp[0],
        "cloud_deleted_rows": cloud_fp[1],
        "local_active_rows": len(prod_active_ids) if prod_active_ids is not None else local_fp[0],
        "buckets_scanned": max(1, range_stats["buckets_scanned"]),
        "diff_buckets": max(1 if has_diff else 0, range_stats["diff_buckets"]),
        "meta_rows_scanned": len(meta_rows),
        "cloud_only_ids": cloud_only_ids,
        "local_only_ids": local_only_ids,
        "version_drift_ids": version_drift_ids,
        "unpropagated_delete_ids": unpropagated_delete_ids,
    }


def _make_watermark_record(cloud_max_ts: str, cloud_total_cnt: int, fp: HashFingerprint) -> Dict[str, Any]:
    return {
        "max_updated_at": cloud_max_ts,
        "total_cnt": int(cloud_total_cnt),
        "active_cnt": int(fp[0]),
        "deleted_cnt": int(fp[1]),
        "fingerprint": [int(x) for x in fp],
        "verified_at": _utc_now_iso(),
    }


def evaluate_tables_with_three_tier_diff(
    conn_mgr: Any,
    local_conn: sqlite3.Connection,
    *,
    profile_id: str,
    table_list: Sequence[str],
    saved_watermarks: Mapping[str, Mapping[str, Any]],
    prod_active_ids_by_table: Optional[Mapping[str, Set[str]]] = None,
) -> Optional[Dict[str, Any]]:
    """公共三级调度器（供 compare_cloud_with_local_by_hash 与 reconciler 共用）。"""
    optimistic = bool(table_list) and all(t in saved_watermarks for t in table_list)
    cloud_wms, missing_tables, server_now = probe_cloud_watermarks(
        conn_mgr, table_list, optimistic_all_exist=optimistic
    )
    if cloud_wms is None:
        return None

    missing_set = set(missing_tables)
    resolved_diffs: Dict[str, Dict[str, Any]] = {}
    new_watermarks: Dict[str, Dict[str, Any]] = {k: dict(v) for k, v in saved_watermarks.items()}
    need_full_fp_tables: List[str] = []
    cached_baselines: Dict[str, Dict[str, Dict[str, Any]]] = {}
    cached_local_fps: Dict[str, HashFingerprint] = {}

    for tbl in table_list:
        if tbl in missing_set:
            continue
        pk_col = str(SYNC_TABLE_REGISTRY[(profile_id, tbl)]["pk_col"])
        baselines = _load_table_baselines(local_conn, profile_id, tbl)
        cached_baselines[tbl] = baselines
        local_fp = compute_local_table_fingerprint(baselines)
        cached_local_fps[tbl] = local_fp
        prod_ids = prod_active_ids_by_table.get(tbl) if prod_active_ids_by_table is not None else None
        base_active_ids = {eid for eid, info in baselines.items() if not info.get("is_deleted")}
        local_matches_prod = prod_ids is None or (prod_ids == base_active_ids)

        cloud_max_ts, cloud_total_cnt = cloud_wms.get(tbl, ("", 0))
        saved_wm = saved_watermarks.get(tbl)

        # L0：索引水位快筛（0 全表哈希扫描）
        if _watermark_matches_l0(saved_wm, cloud_max_ts, cloud_total_cnt, local_fp, local_matches_prod):
            resolved_diffs[tbl] = {
                "matched": True,
                "compare_method": "watermark_fast_path",
                "cloud_active_rows": local_fp[0],
                "cloud_deleted_rows": local_fp[1],
                "local_active_rows": len(prod_ids) if prod_ids is not None else local_fp[0],
                "buckets_scanned": 0,
                "diff_buckets": 0,
                "meta_rows_scanned": 0,
                "cloud_only_ids": [],
                "local_only_ids": [],
                "version_drift_ids": [],
                "unpropagated_delete_ids": [],
            }
            if cloud_total_cnt == 0 and tbl not in new_watermarks:
                new_watermarks[tbl] = _make_watermark_record("", 0, _ZERO_FINGERPRINT)
            continue

        # L1：时间索引增量窗口
        inc_diff = _try_l1_incremental_window(
            conn_mgr,
            table_name=tbl,
            pk_col=pk_col,
            saved_wm=saved_wm,
            cloud_max_ts=cloud_max_ts,
            cloud_total_cnt=cloud_total_cnt,
            local_fp=local_fp,
            baselines=baselines,
            prod_active_ids=prod_ids,
            local_matches_prod=local_matches_prod,
        )
        if inc_diff is not None:
            resolved_diffs[tbl] = inc_diff
            if inc_diff["matched"]:
                new_watermarks[tbl] = _make_watermark_record(cloud_max_ts, cloud_total_cnt, local_fp)
            continue

        need_full_fp_tables.append(tbl)

    # L2/L3：仅对未通过 L0/L1 解决的表执行表级指纹 + 有序主键 Range Scan
    if need_full_fp_tables:
        cloud_fps = probe_cloud_table_fingerprints_subset(conn_mgr, profile_id, need_full_fp_tables)
        if cloud_fps is None:
            return None
        for tbl in need_full_fp_tables:
            pk_col = str(SYNC_TABLE_REGISTRY[(profile_id, tbl)]["pk_col"])
            cloud_fp = cloud_fps.get(tbl, _ZERO_FINGERPRINT)
            prod_ids = prod_active_ids_by_table.get(tbl) if prod_active_ids_by_table is not None else None
            diff_info = diff_table_with_pk_ranges(
                conn_mgr,
                table_name=tbl,
                pk_col=pk_col,
                cloud_fp=cloud_fp,
                baselines=cached_baselines[tbl],
                prod_active_ids=prod_ids,
            )
            resolved_diffs[tbl] = diff_info
            if diff_info["matched"]:
                c_ts, c_tot = cloud_wms.get(tbl, ("", 0))
                new_watermarks[tbl] = _make_watermark_record(c_ts, c_tot, cloud_fp)

    return {
        "missing_tables": missing_tables,
        "server_upper_bound": server_now,
        "cloud_watermarks": cloud_wms,
        "resolved_diffs": resolved_diffs,
        "updated_watermarks": new_watermarks,
    }


def _apply_fetched_diff_rows_to_shadow(
    shadow_strain_db: Path,
    shadow_seq_db: Path,
    *,
    profile_id: str,
    table_name: str,
    diff_rows: Sequence[Dict[str, Any]],
) -> int:
    if not diff_rows:
        return 0
    local_applier.ensure_local_biobank_schema(shadow_strain_db, shadow_seq_db)
    with closing(sqlite3.connect(shadow_strain_db)) as s_conn, closing(
        sqlite3.connect(shadow_seq_db)
    ) as q_conn:
        apply_res = local_applier.apply_pulled_page_in_tx(
            s_conn, q_conn, db_target=profile_id, table_name=table_name, rows=list(diff_rows)
        )
        q_conn.commit()
        s_conn.commit()
        return int(apply_res.get("deleted") or 0)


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
    """三级索引驱动对比入口（L0 水位快筛 -> L1 增量窗口 -> L2/L3 主键 Range Scan 按需拉回差异行）。"""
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
    prod_active_ids_by_table: Dict[str, Set[str]] = {}
    for tbl in table_list:
        pk_col = str(SYNC_TABLE_REGISTRY[(pid, tbl)]["pk_col"])
        prod_active_ids_by_table[tbl] = {
            str(r.get(pk_col) or "").strip()
            for r in (prod_extracted.get(tbl) or [])
            if str(r.get(pk_col) or "").strip()
        }

    saved_watermarks = outbox_store.load_hash_watermarks(pid, db_path=prod_strain_db)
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
        with closing(sqlite3.connect(prod_strain_db)) as prod_conn:
            prod_conn.row_factory = sqlite3.Row
            eval_res = evaluate_tables_with_three_tier_diff(
                conn_mgr,
                prod_conn,
                profile_id=pid,
                table_list=table_list,
                saved_watermarks=saved_watermarks,
                prod_active_ids_by_table=prod_active_ids_by_table,
            )

        if eval_res is None:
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

        server_upper_bound = str(eval_res.get("server_upper_bound") or "")
        if not server_upper_bound:
            server_upper_bound = pull_engine._fetch_server_upper_bound(conn_mgr)

        missing_tables = list(eval_res["missing_tables"])
        missing_set = set(missing_tables)
        resolved_diffs: Dict[str, Dict[str, Any]] = eval_res["resolved_diffs"]
        tables_need_fetch = [
            tbl
            for tbl in table_list
            if tbl not in missing_set
            and not resolved_diffs[tbl]["matched"]
            and (
                resolved_diffs[tbl]["cloud_only_ids"]
                or resolved_diffs[tbl]["version_drift_ids"]
                or resolved_diffs[tbl]["unpropagated_delete_ids"]
            )
        ]
        columns_by_table = (
            fetch_cloud_columns_for_tables(conn_mgr, tables_need_fetch) if tables_need_fetch else {}
        )

        for idx, tbl in enumerate(table_list):
            if tbl in missing_set:
                prod_cnt = len(prod_active_ids_by_table.get(tbl, set()))
                tbl_matched = prod_cnt == 0
                if not tbl_matched:
                    all_matched = False
                    diff_tables.append(tbl)
                comparison_tables[tbl] = {
                    "shadow_count": 0,
                    "prod_count": prod_cnt,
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

            diff_info = resolved_diffs[tbl]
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
                    pk_col = str(SYNC_TABLE_REGISTRY[(pid, tbl)]["pk_col"])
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
                    deleted_this_table = _apply_fetched_diff_rows_to_shadow(
                        shadow_strain_db,
                        shadow_seq_db,
                        profile_id=pid,
                        table_name=tbl,
                        diff_rows=diff_rows,
                    )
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

        outbox_store.save_hash_watermarks(pid, eval_res["updated_watermarks"], db_path=prod_strain_db)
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
        "elapsed_sec": round(max(0.0, time.monotonic() - started_mono), 2),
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
    "compute_local_table_fingerprint",
    "crc32_u32",
    "diff_table_with_pk_ranges",
    "evaluate_tables_with_three_tier_diff",
    "fetch_cloud_columns_for_tables",
    "fetch_cloud_pk_range_metadata",
    "fetch_cloud_rows_by_pks",
    "probe_cloud_pk_range_fingerprints",
    "probe_cloud_table_fingerprints_subset",
    "probe_cloud_watermarks",
]
