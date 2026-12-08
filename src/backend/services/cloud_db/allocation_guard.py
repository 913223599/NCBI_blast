# -*- coding: utf-8 -*-
"""
多端并发选号/孔位云端只读探测与离线临时编号 (TMP-) 转正守卫模块。

职责边界：
- 在线发放正式菌株/噬菌体编号及分配冻存盒孔位前，只读查询云端已占用号段与孔位；
- 缺驱动、缺配置或断网超时时优雅降级，不阻断离线临时编号建档；
- 联网后将 TMP-<设备短码>-<序号> 临时编号原子转正为正式编号，并在同事务内写出 Outbox。
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
import sqlite3
import ssl
import sys
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db import outbox_store, row_mapper, write_hooks
from src.backend.services.cloud_db_config_service import (
    CloudDbConfigService,
    get_cloud_db_config_service,
)

logger = logging.getLogger(__name__)

_VALID_PROFILES: frozenset[str] = frozenset({"bacterial", "viral"})
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")
_FORMAL_CODE_RE = re.compile(r"^([A-Z]{4}|ZJ)(?:[-BGPT]?)(\d{3,6})(?:-P\d+)?$")


def _degraded_probe_result(
    profile_id: str,
    genus_code: str,
    reason: str,
) -> Dict[str, Any]:
    return {
        "online": False,
        "degraded": True,
        "reason": reason,
        "profile_id": profile_id,
        "genus_code": genus_code,
        "max_serial": 0,
        "occupied_codes": [],
        "occupied_slots_by_box": {},
    }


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
    mode = str(ssl_mode or "verify_identity").strip()
    if mode == "disabled":
        return None
    ca_file = _resolve_ca_file(custom_ca_path)
    ctx = ssl.create_default_context(cafile=ca_file)
    if mode == "verify_identity":
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx
    if mode == "verify_ca":
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _open_readonly_cloud_conn(
    profile_id: str,
    config_service: Optional[CloudDbConfigService],
    connection_factory: Optional[Callable[[], Any]],
) -> Tuple[Optional[Any], Optional[str]]:
    if connection_factory is not None:
        return connection_factory(), None

    pymysql_mod = _load_pymysql_module()
    if pymysql_mod is None:
        return None, "pymysql_not_installed"

    svc = config_service or get_cloud_db_config_service()
    effective, password = svc._resolve_effective_probe_params(profile_id, None)
    if (
        not effective.get("host")
        or not effective.get("database")
        or not effective.get("username")
        or not password
    ):
        return None, "cloud_config_incomplete"

    db_name = str(effective["database"]).strip()
    if not _IDENTIFIER_RE.match(db_name):
        return None, "invalid_database_identifier"

    connect_kwargs: Dict[str, Any] = {
        "host": effective["host"],
        "port": int(effective.get("port") or 4000),
        "user": effective["username"],
        "password": password,
        "connect_timeout": min(max(int(effective.get("connect_timeout_sec") or 5), 1), 5),
        "read_timeout": min(max(int(effective.get("read_timeout_sec") or 10), 1), 10),
        "write_timeout": min(max(int(effective.get("write_timeout_sec") or 10), 1), 10),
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

    conn = pymysql_mod.connect(**connect_kwargs)
    with conn.cursor() as cursor:
        cursor.execute(f"USE `{db_name}`")
    return conn, None


def _parse_sample_probe_row(row: Any) -> Tuple[str, int]:
    if isinstance(row, Mapping):
        code = str(row.get("active_sample_code") or row.get("sample_code") or "").strip()
        serial = int(row.get("code_serial") or 0)
        return code, serial
    code = str(row[0] or "").strip() if len(row) > 0 else ""
    serial = int(row[1] or 0) if len(row) > 1 and row[1] is not None else 0
    return code, serial


def _parse_slot_probe_row(row: Any) -> Optional[Tuple[str, int]]:
    if isinstance(row, Mapping):
        raw_key = str(row.get("active_slot_key") or "").strip()
        if "#" in raw_key:
            box_part, slot_part = raw_key.rsplit("#", 1)
            if box_part and slot_part.isdigit():
                return box_part.strip(), int(slot_part)
        box_id = str(row.get("box_id") or "").strip()
        slot_num = row.get("slot_number")
        if box_id and slot_num is not None:
            return box_id, int(slot_num)
        return None

    raw_key = str(row[0] or "").strip() if len(row) > 0 else ""
    if "#" in raw_key:
        box_part, slot_part = raw_key.rsplit("#", 1)
        if box_part and slot_part.isdigit():
            return box_part.strip(), int(slot_part)
    return None


def probe_cloud_occupied_codes_and_slots(
    profile_id: str,
    genus_code: str,
    *,
    box_ids: Sequence[str] = (),
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """只读查询云端指定属的最大流水号、已占编号及目标盒号已占孔位；异常时优雅降级。"""
    profile = str(profile_id or "").strip().lower()
    clean_genus = str(genus_code or "").strip().upper()
    if profile not in _VALID_PROFILES:
        return _degraded_probe_result(profile, clean_genus, f"invalid_profile_id:{profile}")

    clean_boxes: List[str] = []
    seen_boxes: Set[str] = set()
    for raw_box in box_ids:
        bid = str(raw_box or "").strip()
        if bid and bid not in seen_boxes:
            seen_boxes.add(bid)
            clean_boxes.append(bid)

    conn: Optional[Any] = None
    try:
        conn, reason = _open_readonly_cloud_conn(profile, config_service, connection_factory)
        if conn is None:
            return _degraded_probe_result(profile, clean_genus, reason or "connection_unavailable")

        sample_table = "bacterial_samples" if profile == "bacterial" else "viral_samples"
        max_serial = 0
        occupied_codes_set: Set[str] = set()
        occupied_slots_sets: Dict[str, Set[int]] = {}

        with conn.cursor() as cursor:
            if clean_genus:
                cursor.execute(
                    f"""
                    SELECT active_sample_code, code_serial
                    FROM `{sample_table}`
                    WHERE code_genus = %s AND deleted_at IS NULL
                    """,
                    (clean_genus,),
                )
                for row in cursor.fetchall() or ():
                    code, serial = _parse_sample_probe_row(row)
                    if serial > max_serial:
                        max_serial = serial
                    if code:
                        occupied_codes_set.add(code)

            if clean_boxes:
                placeholders = ", ".join(["%s"] * len(clean_boxes))
                cursor.execute(
                    f"""
                    SELECT active_slot_key
                    FROM `sample_slot_occupancies`
                    WHERE box_id IN ({placeholders})
                      AND deleted_at IS NULL
                      AND active_slot_key IS NOT NULL
                    """,
                    tuple(clean_boxes),
                )
                for row in cursor.fetchall() or ():
                    parsed = _parse_slot_probe_row(row)
                    if parsed is None:
                        continue
                    box_key, slot_num = parsed
                    occupied_slots_sets.setdefault(box_key, set()).add(slot_num)

        occupied_slots_by_box = {
            box_key: sorted(slot_nums)
            for box_key, slot_nums in occupied_slots_sets.items()
        }
        return {
            "online": True,
            "degraded": False,
            "reason": "",
            "profile_id": profile,
            "genus_code": clean_genus,
            "max_serial": max_serial,
            "occupied_codes": sorted(occupied_codes_set),
            "occupied_slots_by_box": occupied_slots_by_box,
        }
    except Exception as exc:
        logger.warning(
            "云端选号/孔位只读探测失败并降级 (profile=%s, genus=%s): %s",
            profile,
            clean_genus,
            exc,
        )
        return _degraded_probe_result(profile, clean_genus, str(exc))
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception as exc:
                logger.debug("关闭云端探测连接忽略异常: %s", exc)


def generate_offline_temp_code(device_id: str, seq_num: int) -> str:
    """按契约生成离线临时样本编号: TMP-<设备短码>-<序号>（如 TMP-42F405-0001）。"""
    raw = str(device_id or "").strip()
    if raw.lower().startswith(("dev_", "dev-")):
        raw = raw[4:]
    alnum = "".join(ch for ch in raw if ch.isalnum()).upper()
    short_code = alnum[:6] if alnum else "000000"
    seq = max(1, int(seq_num))
    return f"TMP-{short_code}-{seq:04d}"


def _parse_formal_code_parts(sample_code: str) -> Tuple[Optional[str], Optional[int]]:
    upper = str(sample_code or "").strip().upper()
    match = _FORMAL_CODE_RE.match(upper)
    if match:
        return match.group(1), int(match.group(2))
    return None, None


def _validate_promotion_mappings(
    profile: str,
    mappings: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    if profile not in _VALID_PROFILES:
        raise ValueError(f"不支持的云端库类型 profile_id: {profile}")

    cleaned: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    seen_new_codes: Set[str] = set()

    for idx, item in enumerate(mappings):
        sid = str(item.get("sample_id") or "").strip()
        new_code = str(item.get("new_sample_code") or "").strip()
        if not sid or not new_code:
            raise ValueError(f"第 {idx + 1} 条转正映射缺少 sample_id 或 new_sample_code")
        if row_mapper.is_temp_sample_code(new_code):
            raise ValueError(f"目标正式编号不得包含临时前缀 TMP-: {new_code}")
        if sid in seen_ids:
            raise ValueError(f"存在重复的待转正 sample_id: {sid}")
        if new_code in seen_new_codes:
            raise ValueError(f"批次内目标正式编号重复: {new_code}")
        seen_ids.add(sid)
        seen_new_codes.add(new_code)

        cleaned_item: Dict[str, Any] = {
            "sample_id": sid,
            "new_sample_code": new_code,
        }
        if "box_id" in item and item.get("box_id") is not None:
            cleaned_item["box_id"] = str(item.get("box_id") or "").strip()
        if "position" in item and item.get("position") is not None:
            cleaned_item["position"] = str(item.get("position") or "").strip()
        cleaned.append(cleaned_item)
    return cleaned


def _update_record_metadata_json(
    raw_meta: Any,
    *,
    code_genus: Optional[str],
    box_id: Optional[str],
) -> str:
    meta = row_mapper._parse_json_dict(raw_meta)
    if code_genus:
        meta["genusCode"] = code_genus
    if box_id is not None and box_id != "":
        meta["boxCode"] = box_id
    return json.dumps(meta, ensure_ascii=False)


def promote_temp_sample_codes(
    profile_id: str,
    mappings: Sequence[Dict[str, str]],
    *,
    strain_db_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    在同一本地事务中将离线临时编号转正为正式编号，并写入 sync_outbox。

    mappings 每一项格式:
    {"sample_id": ..., "new_sample_code": ..., "box_id": ..., "position": ...}
    """
    profile = str(profile_id or "").strip().lower()
    cleaned_mappings = _validate_promotion_mappings(profile, mappings)
    if not cleaned_mappings:
        return {
            "success": True,
            "ok": True,
            "profile_id": profile,
            "promoted_count": 0,
            "promoted": [],
        }

    db_file = Path(strain_db_path) if strain_db_path is not None else outbox_store.DEFAULT_STRAIN_DB_PATH
    sample_ids = [m["sample_id"] for m in cleaned_mappings]
    default_category = "B" if profile == "bacterial" else "P"

    touched_targets: List[str] = []
    promoted_items: List[Dict[str, Any]] = []

    with closing(sqlite3.connect(db_file)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")

        placeholders = ", ".join(["?"] * len(sample_ids))
        existing_rows = conn.execute(
            f"SELECT * FROM records WHERE id IN ({placeholders})",
            tuple(sample_ids),
        ).fetchall()
        old_rows_by_id: Dict[str, Dict[str, Any]] = {
            str(r["id"]): dict(r) for r in existing_rows
        }

        missing_ids = [sid for sid in sample_ids if sid not in old_rows_by_id]
        if missing_ids:
            raise LookupError(f"待转正样本记录不存在: {', '.join(missing_ids)}")

        target_codes = [m["new_sample_code"] for m in cleaned_mappings]
        code_ph = ", ".join(["?"] * len(target_codes))
        conflict_rows = conn.execute(
            f"SELECT id, sample_code FROM records WHERE sample_code IN ({code_ph})",
            tuple(target_codes),
        ).fetchall()
        sample_id_set = set(sample_ids)
        for crow in conflict_rows:
            if str(crow["id"]) not in sample_id_set:
                raise ValueError(
                    f"目标编号 {crow['sample_code']} 已被本地记录 {crow['id']} 占用"
                )

        new_rows: List[Dict[str, Any]] = []
        for item in cleaned_mappings:
            sid = item["sample_id"]
            old_row = old_rows_by_id[sid]
            new_code = item["new_sample_code"]
            parsed_genus, parsed_serial = _parse_formal_code_parts(new_code)

            next_genus = parsed_genus if parsed_genus is not None else old_row.get("code_genus")
            next_serial = parsed_serial if parsed_serial is not None else old_row.get("code_serial")
            next_category = old_row.get("code_category") or default_category
            next_box_id = item["box_id"] if "box_id" in item else old_row.get("box_id")
            next_position = item["position"] if "position" in item else old_row.get("position")
            next_meta = _update_record_metadata_json(
                old_row.get("metadata"),
                code_genus=str(next_genus or "") or None,
                box_id=str(next_box_id) if next_box_id is not None else None,
            )

            conn.execute(
                """
                UPDATE records
                SET sample_code = ?,
                    code_genus = ?,
                    code_serial = ?,
                    code_category = ?,
                    box_id = ?,
                    position = ?,
                    metadata = ?
                WHERE id = ?
                """,
                (
                    new_code,
                    next_genus,
                    next_serial,
                    next_category,
                    next_box_id,
                    next_position,
                    next_meta,
                    sid,
                ),
            )
            updated_row = conn.execute("SELECT * FROM records WHERE id = ?", (sid,)).fetchone()
            if updated_row is not None:
                new_rows.append(dict(updated_row))

            promoted_items.append(
                {
                    "sample_id": sid,
                    "old_sample_code": old_row.get("sample_code") or "",
                    "new_sample_code": new_code,
                    "box_id": next_box_id,
                    "position": next_position,
                }
            )

        touched_targets = write_hooks.record_samples_upsert_in_tx(
            conn,
            old_rows_by_id=old_rows_by_id,
            new_rows=new_rows,
        )
        conn.commit()

    write_hooks.emit_after_commit(touched_targets)
    return {
        "success": True,
        "ok": True,
        "profile_id": profile,
        "promoted_count": len(promoted_items),
        "promoted": promoted_items,
    }
