# -*- coding: utf-8 -*-
"""
TiDB Cloud 同步冲突人工处置与多主机首次切换生产库碰撞预检服务（Phase 2C）。

职责边界：
- 对云端仅执行只读 SELECT（绝不经此模块直接改写云端业务数据）；
- 支持 3 种冲突处置：adopt_cloud（保留云端）、force_local（仅限 version_conflict 刷新基线排队重推）、dismiss（忽略归档）；
- 安全红线：严禁对 unique_key_conflict、temp_sample_code_blocked、row_payload_too_large 执行 force_local；
- 提供多主机首次切换生产库前的轻量只读碰撞预检（同编号异 UUID、双向差集与推荐同步策略）。
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from src.backend.services.cloud_db import local_applier, outbox_store, push_engine, row_mapper
from src.backend.services.cloud_db.schema_registry import (
    SYNC_TABLE_REGISTRY,
    get_tables_for_profile,
)
from src.backend.services.cloud_db_config_service import CloudDbConfigService

logger = logging.getLogger(__name__)

_VALID_RESOLUTIONS: frozenset[str] = frozenset({"adopt_cloud", "force_local", "dismiss"})
_FORCE_LOCAL_BLOCKED_TYPES: frozenset[str] = frozenset(
    {
        "unique_key_conflict",
        "temp_sample_code_blocked",
        "row_payload_too_large",
    }
)
_PREFLIGHT_PAGE_SIZE = 1000


def _utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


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


def _fetch_remote_row_by_pk(
    conn_mgr: Any,
    *,
    profile_id: str,
    table_name: str,
    pk_col: str,
    pk_value: str,
    cols: Sequence[str],
) -> Optional[Dict[str, Any]]:
    col_sql = ", ".join(f"`{c}`" for c in cols)
    sql = f"SELECT {col_sql} FROM `{table_name}` WHERE `{pk_col}` = %s"
    rows = _exec_readonly_select(conn_mgr, sql, (pk_value,), cols)
    return rows[0] if rows else None


def _handle_dismiss(
    *,
    conflict: Dict[str, Any],
    resolution_note: str,
    eff_strain_db: Path,
) -> Dict[str, Any]:
    cid = str(conflict["conflict_id"])
    pid = str(conflict["db_target"])
    table_name = str(conflict["table_name"])
    entity_id = str(conflict["entity_id"])

    cleared = outbox_store.clear_entity_outbox_conflicts(
        pid, table_name, entity_id, new_status="pushed", db_path=eff_strain_db
    )
    outbox_store.mark_conflict_resolved(
        cid,
        status="dismissed",
        resolution_note=resolution_note,
        db_path=eff_strain_db,
    )
    return {
        "success": True,
        "ok": True,
        "conflict_id": cid,
        "db_target": pid,
        "table_name": table_name,
        "entity_id": entity_id,
        "resolution": "dismiss",
        "status": "dismissed",
        "cleared_outbox_count": cleared,
    }


def _handle_adopt_cloud(
    *,
    conflict: Dict[str, Any],
    pk_col: str,
    resolution_note: str,
    eff_strain_db: Path,
    eff_seq_db: Path,
    config_service: Optional[CloudDbConfigService],
    connection_factory: Optional[Callable[[], Any]],
) -> Dict[str, Any]:
    cid = str(conflict["conflict_id"])
    pid = str(conflict["db_target"])
    table_name = str(conflict["table_name"])
    entity_id = str(conflict["entity_id"])

    effective, password, pymysql_mod, err_res = _resolve_read_deps(
        pid, config_service, connection_factory
    )
    if err_res is not None:
        return err_res

    conn_mgr = push_engine._SegmentedConnectionManager(
        profile_id=pid,
        max_batches_per_conn=10,
        max_conn_seconds=120,
        effective=effective,
        password=password,
        pymysql_mod=pymysql_mod,
        connection_factory=connection_factory,
    )
    cols = push_engine._build_select_columns(pid, table_name)
    adopted_remote = False
    cleaned_local_draft = False
    synced_remote_pk = ""

    try:
        remote_row = _fetch_remote_row_by_pk(
            conn_mgr,
            profile_id=pid,
            table_name=table_name,
            pk_col=pk_col,
            pk_value=entity_id,
            cols=cols,
        )
        rows_to_apply: List[Dict[str, Any]] = []
        if remote_row is not None:
            rows_to_apply.append(remote_row)
            adopted_remote = True
        else:
            # 本地新造碰撞草稿在云端不存在：写入删除墓碑清理本地冲突记录
            rows_to_apply.append({pk_col: entity_id, "deleted_at": _utc_now_str()})
            cleaned_local_draft = True

            remote_summary = conflict.get("remote_summary") or {}
            remote_pk = str(remote_summary.get(pk_col) or "").strip()
            if remote_pk and remote_pk != entity_id:
                occupant_row = _fetch_remote_row_by_pk(
                    conn_mgr,
                    profile_id=pid,
                    table_name=table_name,
                    pk_col=pk_col,
                    pk_value=remote_pk,
                    cols=cols,
                )
                if occupant_row is not None:
                    rows_to_apply.append(occupant_row)
                    synced_remote_pk = remote_pk

        with closing(sqlite3.connect(eff_strain_db)) as strain_conn, closing(
            sqlite3.connect(eff_seq_db)
        ) as seq_conn:
            strain_conn.row_factory = sqlite3.Row
            seq_conn.row_factory = sqlite3.Row
            strain_conn.execute("PRAGMA busy_timeout=5000")
            seq_conn.execute("PRAGMA busy_timeout=5000")
            local_applier.apply_pulled_page_in_tx(
                strain_conn,
                seq_conn,
                db_target=pid,
                table_name=table_name,
                rows=rows_to_apply,
            )
            seq_conn.commit()
            strain_conn.commit()

        local_applier.refresh_pulled_entity_hashes(
            pid,
            strain_db_path=eff_strain_db,
            sequences_db_path=eff_seq_db,
            outbox_db_path=eff_strain_db,
        )
    except Exception as exc:
        logger.warning("adopt_cloud 处置冲突失败 (%s): %s", cid, exc)
        return {
            "success": False,
            "ok": False,
            "conflict_id": cid,
            "error_code": "adopt_cloud_failed",
            "error": str(exc),
        }
    finally:
        conn_mgr.close()

    cleared = outbox_store.clear_entity_outbox_conflicts(
        pid, table_name, entity_id, new_status="pushed", db_path=eff_strain_db
    )
    outbox_store.mark_conflict_resolved(
        cid,
        status="resolved",
        resolution_note=resolution_note,
        db_path=eff_strain_db,
    )
    return {
        "success": True,
        "ok": True,
        "conflict_id": cid,
        "db_target": pid,
        "table_name": table_name,
        "entity_id": entity_id,
        "resolution": "adopt_cloud",
        "status": "resolved",
        "adopted_remote_row": adopted_remote,
        "cleaned_local_draft": cleaned_local_draft,
        "synced_remote_pk": synced_remote_pk,
        "cleared_outbox_count": cleared,
    }


def _handle_force_local(
    *,
    conflict: Dict[str, Any],
    pk_col: str,
    resolution_note: str,
    eff_strain_db: Path,
    config_service: Optional[CloudDbConfigService],
    connection_factory: Optional[Callable[[], Any]],
) -> Dict[str, Any]:
    cid = str(conflict["conflict_id"])
    pid = str(conflict["db_target"])
    table_name = str(conflict["table_name"])
    entity_id = str(conflict["entity_id"])
    conflict_type = str(conflict.get("conflict_type") or "").strip()

    if conflict_type in _FORCE_LOCAL_BLOCKED_TYPES or conflict_type != "version_conflict":
        return {
            "success": False,
            "ok": False,
            "conflict_id": cid,
            "conflict_type": conflict_type,
            "error_code": "force_local_not_allowed",
            "error": (
                f"冲突类型 {conflict_type or 'unknown'} 禁止强覆本地版本到云端，"
                "请改为保留云端版本（adopt_cloud）或修改本地业务键后重新入队。"
            ),
        }

    effective, password, pymysql_mod, err_res = _resolve_read_deps(
        pid, config_service, connection_factory
    )
    if err_res is not None:
        return err_res

    conn_mgr = push_engine._SegmentedConnectionManager(
        profile_id=pid,
        max_batches_per_conn=10,
        max_conn_seconds=120,
        effective=effective,
        password=password,
        pymysql_mod=pymysql_mod,
        connection_factory=connection_factory,
    )
    try:
        remote_row = _fetch_remote_row_by_pk(
            conn_mgr,
            profile_id=pid,
            table_name=table_name,
            pk_col=pk_col,
            pk_value=entity_id,
            cols=[pk_col, "sync_version", "updated_at", "deleted_at"],
        )
    except Exception as exc:
        logger.warning("force_local 查询云端当前版本失败 (%s): %s", cid, exc)
        return {
            "success": False,
            "ok": False,
            "conflict_id": cid,
            "error_code": "force_local_query_failed",
            "error": str(exc),
        }
    finally:
        conn_mgr.close()

    if remote_row is not None:
        remote_ver = max(1, int(remote_row.get("sync_version") or 1))
        remote_updated = local_applier.format_remote_ts(remote_row.get("updated_at"))
        is_deleted = local_applier._is_row_deleted(remote_row)
    else:
        remote_ver = max(1, int(conflict.get("remote_sync_version") or 1))
        remote_updated = ""
        is_deleted = False

    now = _utc_now_iso()
    with closing(sqlite3.connect(eff_strain_db)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        outbox_store.upsert_entity_versions_in_tx(
            conn,
            db_target=pid,
            table_name=table_name,
            entries=[
                {
                    "entity_id": entity_id,
                    "remote_sync_version": remote_ver,
                    "remote_updated_at": remote_updated,
                    "is_deleted": is_deleted,
                }
            ],
        )
        cur = conn.execute(
            """
            UPDATE sync_outbox
            SET base_sync_version = ?,
                status = 'pending',
                error_code = '',
                error_message = '',
                updated_at = ?
            WHERE db_target = ? AND table_name = ? AND entity_id = ? AND status = 'conflict'
            """,
            (remote_ver, now, pid, table_name, entity_id),
        )
        requeued_count = int(cur.rowcount or 0)
        if requeued_count == 0:
            cur_pending = conn.execute(
                """
                UPDATE sync_outbox
                SET base_sync_version = ?, updated_at = ?
                WHERE db_target = ? AND table_name = ? AND entity_id = ? AND status = 'pending'
                """,
                (remote_ver, now, pid, table_name, entity_id),
            )
            requeued_count = int(cur_pending.rowcount or 0)
        conn.commit()

    outbox_store.mark_conflict_resolved(
        cid,
        status="resolved",
        resolution_note=resolution_note,
        db_path=eff_strain_db,
    )
    return {
        "success": True,
        "ok": True,
        "conflict_id": cid,
        "db_target": pid,
        "table_name": table_name,
        "entity_id": entity_id,
        "resolution": "force_local",
        "status": "resolved",
        "remote_sync_version": remote_ver,
        "requeued_outbox_count": requeued_count,
    }


def resolve_conflict(
    conflict_id: str,
    *,
    resolution: str,
    resolution_note: str = "",
    target_mode: str = "production",
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """人工处置单条云端同步冲突（adopt_cloud / force_local / dismiss）。"""
    action = str(resolution or "").strip().lower()
    if action not in _VALID_RESOLUTIONS:
        return {
            "success": False,
            "ok": False,
            "conflict_id": str(conflict_id or ""),
            "error_code": "invalid_resolution",
            "error": f"不支持的冲突处置动作: {resolution}（仅支持 adopt_cloud / force_local / dismiss）",
        }

    mode = str(target_mode or "production").strip().lower()
    eff_strain_db, eff_seq_db = local_applier.resolve_target_db_paths(
        mode,
        strain_db_path=strain_db_path,
        sequences_db_path=sequences_db_path,
    )
    local_applier.ensure_local_biobank_schema(eff_strain_db, eff_seq_db)

    cid = str(conflict_id or "").strip()
    conflict = outbox_store.get_conflict_by_id(cid, db_path=eff_strain_db)
    if conflict is None:
        return {
            "success": False,
            "ok": False,
            "conflict_id": cid,
            "error_code": "conflict_not_found",
            "error": f"未找到冲突记录: {cid}",
        }
    if str(conflict.get("status") or "").lower() != "open":
        return {
            "success": False,
            "ok": False,
            "conflict_id": cid,
            "status": conflict.get("status"),
            "error_code": "conflict_already_handled",
            "error": f"冲突 {cid} 当前状态为 {conflict.get('status')}，不可重复处置。",
        }

    pid = str(conflict["db_target"])
    table_name = str(conflict["table_name"])
    spec = SYNC_TABLE_REGISTRY.get((pid, table_name))
    if spec is None:
        return {
            "success": False,
            "ok": False,
            "conflict_id": cid,
            "error_code": "unknown_sync_table",
            "error": f"未知同步表定义: ({pid}, {table_name})",
        }
    pk_col = str(spec["pk_col"])

    if action == "dismiss":
        return _handle_dismiss(
            conflict=conflict,
            resolution_note=resolution_note,
            eff_strain_db=eff_strain_db,
        )
    if action == "force_local":
        return _handle_force_local(
            conflict=conflict,
            pk_col=pk_col,
            resolution_note=resolution_note,
            eff_strain_db=eff_strain_db,
            config_service=config_service,
            connection_factory=connection_factory,
        )
    return _handle_adopt_cloud(
        conflict=conflict,
        pk_col=pk_col,
        resolution_note=resolution_note,
        eff_strain_db=eff_strain_db,
        eff_seq_db=eff_seq_db,
        config_service=config_service,
        connection_factory=connection_factory,
    )


def _scan_cloud_samples_lightweight(
    conn_mgr: Any,
    samples_table: str,
) -> List[Dict[str, Any]]:
    cols = ["id", "sample_code", "active_sample_code", "sync_version", "deleted_at"]
    col_sql = ", ".join(f"`{c}`" for c in cols)
    collected: List[Dict[str, Any]] = []
    last_id: Optional[str] = None

    while True:
        if last_id is None:
            sql = f"SELECT {col_sql} FROM `{samples_table}` ORDER BY `id` ASC LIMIT %s"
            params: Tuple[Any, ...] = (_PREFLIGHT_PAGE_SIZE,)
        else:
            sql = (
                f"SELECT {col_sql} FROM `{samples_table}` "
                "WHERE `id` > %s ORDER BY `id` ASC LIMIT %s"
            )
            params = (last_id, _PREFLIGHT_PAGE_SIZE)

        page = _exec_readonly_select(conn_mgr, sql, params, cols)
        if not page:
            break
        collected.extend(page)
        last_id = str(page[-1].get("id") or "")
        if len(page) < _PREFLIGHT_PAGE_SIZE:
            break
    return collected


def _decide_merge_action(
    *,
    conflict_count: int,
    only_local_count: int,
    only_cloud_count: int,
) -> Tuple[str, str]:
    if conflict_count > 0:
        return (
            "resolve_duplicate_codes_before_sync",
            f"发现 {conflict_count} 组同编号不同 UUID 的样本冲突，须先人工消除重号后再同步。",
        )
    if only_local_count > 0 and only_cloud_count > 0:
        return (
            "push_first_then_pull",
            f"本地独有 {only_local_count} 条且云端独有 {only_cloud_count} 条，建议先全量推送本地新增再执行拉取合并。",
        )
    if only_local_count > 0:
        return (
            "push_only",
            f"仅本地存在 {only_local_count} 条待上云记录，可直接推送至生产云库。",
        )
    if only_cloud_count > 0:
        return (
            "pull_only",
            f"仅云端存在 {only_cloud_count} 条记录，可直接从生产云库拉取到本地。",
        )
    return ("clean_match", "本地与云端样本主键及编号完全匹配，可直接开启双向同步。")


def preflight_production_merge(
    profile_id: str,
    *,
    strain_db_path: Optional[Union[str, Path]] = None,
    sequences_db_path: Optional[Union[str, Path]] = None,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """多台存量主机首次接入生产云库前的只读碰撞预检。"""
    pid = str(profile_id or "").strip().lower()
    get_tables_for_profile(pid)
    samples_table = "bacterial_samples" if pid == "bacterial" else "viral_samples"

    eff_strain_db, eff_seq_db = local_applier.resolve_target_db_paths(
        "production",
        strain_db_path=strain_db_path,
        sequences_db_path=sequences_db_path,
    )

    local_samples: List[Dict[str, Any]] = []
    local_freezers: List[Dict[str, Any]] = []
    if eff_strain_db.exists():
        extracted = row_mapper.extract_local_rows_for_target(
            pid,
            strain_db_path=eff_strain_db,
            sequences_db_path=eff_seq_db if eff_seq_db.exists() else None,
        )
        local_samples = list(extracted.get(samples_table, []))
        local_freezers = list(extracted.get("freezers", []))

    effective, password, pymysql_mod, err_res = _resolve_read_deps(
        pid, config_service, connection_factory
    )
    if err_res is not None:
        return err_res

    conn_mgr = push_engine._SegmentedConnectionManager(
        profile_id=pid,
        max_batches_per_conn=10,
        max_conn_seconds=120,
        effective=effective,
        password=password,
        pymysql_mod=pymysql_mod,
        connection_factory=connection_factory,
    )
    try:
        cloud_rows = _scan_cloud_samples_lightweight(conn_mgr, samples_table)
    except Exception as exc:
        logger.warning("生产库合并预检扫描云端失败 (%s): %s", pid, exc)
        return {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "error_code": "preflight_scan_failed",
            "error": str(exc),
        }
    finally:
        conn_mgr.close()

    local_by_id: Dict[str, Dict[str, Any]] = {
        str(r["id"]): r for r in local_samples if str(r.get("id") or "").strip()
    }
    cloud_active_by_id: Dict[str, Dict[str, Any]] = {}
    cloud_active_by_code: Dict[str, Dict[str, Any]] = {}
    cloud_deleted_count = 0

    for row in cloud_rows:
        rid = str(row.get("id") or "").strip()
        if not rid:
            continue
        if local_applier._is_row_deleted(row):
            cloud_deleted_count += 1
            continue
        cloud_active_by_id[rid] = row
        active_code = str(row.get("active_sample_code") or row.get("sample_code") or "").strip()
        if active_code:
            cloud_active_by_code[active_code] = row

    local_ids = set(local_by_id.keys())
    cloud_ids = set(cloud_active_by_id.keys())
    both_ids = local_ids & cloud_ids
    only_local_ids = local_ids - cloud_ids
    only_cloud_ids = cloud_ids - local_ids

    same_code_diff_id_conflicts: List[Dict[str, Any]] = []
    for lid in sorted(local_ids):
        lrow = local_by_id[lid]
        code = str(lrow.get("sample_code") or "").strip()
        if not code:
            continue
        crow = cloud_active_by_code.get(code)
        if crow is None:
            continue
        cid = str(crow.get("id") or "").strip()
        if cid and cid != lid:
            same_code_diff_id_conflicts.append(
                {
                    "sample_code": code,
                    "local_id": lid,
                    "cloud_id": cid,
                    "cloud_sync_version": max(1, int(crow.get("sync_version") or 1)),
                }
            )

    action, reason = _decide_merge_action(
        conflict_count=len(same_code_diff_id_conflicts),
        only_local_count=len(only_local_ids),
        only_cloud_count=len(only_cloud_ids),
    )

    return {
        "success": True,
        "ok": True,
        "profile_id": pid,
        "samples_table": samples_table,
        "local_sample_count": len(local_by_id),
        "local_freezer_count": len(local_freezers),
        "cloud_active_sample_count": len(cloud_active_by_id),
        "cloud_deleted_sample_count": cloud_deleted_count,
        "only_local_count": len(only_local_ids),
        "only_cloud_count": len(only_cloud_ids),
        "both_count": len(both_ids),
        "same_code_diff_id_conflicts": same_code_diff_id_conflicts,
        "recommended_action": action,
        "recommendation_reason": reason,
        "checked_at": _utc_now_iso(),
    }


__all__ = ["preflight_production_merge", "resolve_conflict"]
