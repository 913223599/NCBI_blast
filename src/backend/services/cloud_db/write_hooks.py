# -*- coding: utf-8 -*-
"""
本地 SQLite 业务写路径到 sync_outbox 的同事务实时钩子模块。

职责边界：
- 维护全局写事件监听器列表，供调度器注册并在本地事务提交后触发防抖推送；
- 提供与业务连接同事务执行的 upsert / delete 钩子，保证样本与孔位挪移/软删原子闭环；
- 所有钩子均内置异常防御兜底，绝不因 Outbox 写入异常阻断本地业务保存。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db import outbox_store, row_mapper

logger = logging.getLogger(__name__)

_VALID_TARGETS: frozenset[str] = frozenset({"bacterial", "viral"})
_SAMPLE_CODE_PHAGE_PREFIX_RE = re.compile(r"^[A-Z]{2}P[A-Z]\d+")

_WRITE_LISTENERS: List[Callable[[str], None]] = []
_WRITE_LISTENERS_LOCK = threading.Lock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _normalize_target(db_target: Any) -> Optional[str]:
    cleaned = str(db_target or "").strip().lower()
    return cleaned if cleaned in _VALID_TARGETS else None


def register_local_write_listener(cb: Callable[[str], None]) -> None:
    """注册本地写提交后监听器，回调接收 db_target ('bacterial' 或 'viral')。"""
    if not callable(cb):
        return
    with _WRITE_LISTENERS_LOCK:
        if cb not in _WRITE_LISTENERS:
            _WRITE_LISTENERS.append(cb)


def unregister_local_write_listener(cb: Callable[[str], None]) -> None:
    """注销已注册的本地写提交监听器。"""
    with _WRITE_LISTENERS_LOCK:
        if cb in _WRITE_LISTENERS:
            _WRITE_LISTENERS.remove(cb)


def notify_local_write_listeners(db_target: str) -> None:
    """通知所有监听器指定目标库发生了本地提交，单个回调异常不影响其他监听者。"""
    target = _normalize_target(db_target)
    if target is None:
        return
    with _WRITE_LISTENERS_LOCK:
        snapshot = list(_WRITE_LISTENERS)
    for cb in snapshot:
        try:
            cb(target)
        except Exception as exc:
            logger.warning("本地写事件监听器回调执行失败 (target=%s): %s", target, exc)


def emit_after_commit(targets: Iterable[str]) -> None:
    """仅在本地事务 commit() 成功后调用，去重保序通知关联目标库监听器。"""
    try:
        seen: Set[str] = set()
        for raw_target in targets:
            target = _normalize_target(raw_target)
            if target is None or target in seen:
                continue
            seen.add(target)
            notify_local_write_listeners(target)
    except Exception as exc:
        logger.warning("commit 后广播本地写事件失败: %s", exc)


def _list_conn_tables(conn: sqlite3.Connection) -> Set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(r[0]) for r in rows}


def _safe_get_remote_version(
    conn: sqlite3.Connection,
    db_target: str,
    table_name: str,
    entity_id: str,
) -> int:
    try:
        return outbox_store.get_entity_remote_version(conn, db_target, table_name, entity_id)
    except Exception as exc:
        logger.debug("读取云端版本号基线回退为 1 (%s.%s:%s): %s", db_target, table_name, entity_id, exc)
        return 1


def _resolve_operator_name(
    conn: Optional[sqlite3.Connection] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> str:
    try:
        fn = outbox_store.get_operator_name
        # 若外部单测 monkeypatch 了 get_operator_name，优先尊重测试桩返回值
        if getattr(fn, "__module__", "") != outbox_store.__name__ or conn is None:
            return str(fn(db_path=db_path) or "").strip()

        outbox_store.ensure_outbox_schema(conn)
        row = conn.execute(
            "SELECT state_value FROM cloud_sync_state WHERE state_key = 'operator_name'"
        ).fetchone()
        return str(row[0] or "").strip() if row is not None else ""
    except Exception as exc:
        logger.debug("读取当前操作员名称失败，忽略 updated_by 注入: %s", exc)
        return ""


def _pick_val(row: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return default


def _normalize_record_mapping(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """将 camelCase 与 snake_case 混合的样本记录字典统一为标准本地列字典。"""
    raw_meta = raw.get("metadata")
    if isinstance(raw_meta, dict):
        meta_val: Any = json.dumps(raw_meta, ensure_ascii=False)
    else:
        meta_val = raw_meta

    return {
        "id": str(_pick_val(raw, "id", default="") or "").strip(),
        "name": _pick_val(raw, "name", default=""),
        "accession": _pick_val(raw, "accession", default=""),
        "species": _pick_val(raw, "species", default=""),
        "strain": _pick_val(raw, "strain", default=""),
        "sample_type": _pick_val(raw, "sample_type", "sampleType", default=""),
        "sequence_type": _pick_val(raw, "sequence_type", "sequenceType", default=""),
        "source": _pick_val(raw, "source", default=""),
        "host": _pick_val(raw, "host", default=""),
        "collection_date": _pick_val(raw, "collection_date", "collectionDate", default=""),
        "freezer_id": _pick_val(raw, "freezer_id", "freezerId"),
        "shelf_id": _pick_val(raw, "shelf_id", "shelfId"),
        "cabinet_id": _pick_val(raw, "cabinet_id", "cabinetId"),
        "drawer_id": _pick_val(raw, "drawer_id", "drawerId"),
        "box_id": _pick_val(raw, "box_id", "boxId"),
        "position": _pick_val(raw, "position", default=""),
        "sample_code": _pick_val(raw, "sample_code", "sampleCode", default=""),
        "code_source": _pick_val(raw, "code_source", "codeSource"),
        "code_category": _pick_val(raw, "code_category", "codeCategory"),
        "code_genus": _pick_val(raw, "code_genus", "codeGenus"),
        "code_species": _pick_val(raw, "code_species", "codeSpecies"),
        "code_passage": _pick_val(raw, "code_passage", "codePassage"),
        "code_serial": _pick_val(raw, "code_serial", "codeSerial"),
        "country": _pick_val(raw, "country", default=""),
        "metadata": meta_val,
        "added_at": _pick_val(raw, "added_at", "addedAt", default=""),
    }


def _fetch_sample_lookup_maps(
    conn: sqlite3.Connection,
) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str], Dict[str, str]]:
    sample_targets: Dict[str, str] = {}
    sample_codes: Dict[str, str] = {}
    bacterial_code_to_id: Dict[str, str] = {}
    bacterial_id_to_code: Dict[str, str] = {}

    if "records" not in _list_conn_tables(conn):
        return sample_targets, sample_codes, bacterial_code_to_id, bacterial_id_to_code

    rows = conn.execute(
        "SELECT id, sample_code, code_category, sample_type FROM records"
    ).fetchall()
    for row in rows:
        rid = str(row[0] or "").strip()
        if not rid:
            continue
        scode = str(row[1] or "").strip()
        rec_stub = {
            "id": rid,
            "sample_code": scode,
            "code_category": row[2],
            "sample_type": row[3],
        }
        target = row_mapper._classify_record_target(rec_stub)
        if target is not None:
            sample_targets[rid] = target
        sample_codes[rid] = scode
        if target == "bacterial" and scode:
            bacterial_code_to_id[scode] = rid
            bacterial_id_to_code[rid] = scode
    return sample_targets, sample_codes, bacterial_code_to_id, bacterial_id_to_code


def _extract_slot_pairs(rec: Mapping[str, Any]) -> Tuple[str, List[int], List[Tuple[str, int]]]:
    meta = row_mapper._parse_json_dict(rec.get("metadata"))
    box_id, slots = row_mapper._extract_box_and_slots(
        rec.get("box_id"),
        rec.get("position"),
        meta,
    )
    pairs = [(box_id, int(s)) for s in slots] if box_id and slots else []
    return box_id, slots, pairs


def _classify_sample_row(rec: Dict[str, Any]) -> Optional[str]:
    target = row_mapper._classify_record_target(rec)
    if target is not None:
        return target
    scode = str(rec.get("sample_code") or "").strip().upper()
    if scode and _SAMPLE_CODE_PHAGE_PREFIX_RE.match(scode):
        return "viral"
    return None


def _build_freezer_payload(freezer_row: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    fid = str(freezer_row.get("id") or "").strip()
    if not fid:
        return None
    if "structure" in freezer_row and freezer_row["structure"] is not None:
        raw_structure = freezer_row["structure"]
    elif "structure_json" in freezer_row and freezer_row["structure_json"] is not None:
        raw_structure = freezer_row["structure_json"]
    else:
        raw_structure = freezer_row.get("shelves", [])
    now = _utc_now_iso()
    created_at = str(freezer_row.get("created_at") or freezer_row.get("updated_at") or now)
    updated_at = str(freezer_row.get("updated_at") or created_at)
    return {
        "id": fid,
        "name": str(freezer_row.get("name") or ""),
        "model": str(freezer_row.get("model") or ""),
        "location": str(freezer_row.get("location") or ""),
        "structure_json": row_mapper.compact_freezer_structure_json(raw_structure),
        "sync_version": 1,
        "created_at": created_at,
        "updated_at": updated_at,
        "deleted_at": None,
    }


def record_freezer_upsert_in_tx(
    conn: sqlite3.Connection,
    freezer_row_dict: Mapping[str, Any],
) -> List[str]:
    """在本地业务事务内同时向 bacterial 与 viral 目标写入 freezers upsert 事件。"""
    try:
        base_payload = _build_freezer_payload(freezer_row_dict)
        if base_payload is None:
            return []
        fid = str(base_payload["id"])
        targets: List[str] = []
        for target in ("bacterial", "viral"):
            base_ver = _safe_get_remote_version(conn, target, "freezers", fid)
            payload = dict(base_payload)
            payload["sync_version"] = base_ver
            outbox_store.enqueue_outbox_event(
                target,
                "freezers",
                fid,
                "upsert",
                base_sync_version=base_ver,
                payload=payload,
                conn=conn,
            )
            targets.append(target)
        return targets
    except Exception as exc:
        logger.warning("写入 freezers upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_freezer_delete_in_tx(
    conn: sqlite3.Connection,
    freezer_id: str,
    old_record_rows: Sequence[Mapping[str, Any]] = (),
) -> List[str]:
    """在本地业务事务内写 freezers 软删墓碑，并为级联删除样本写出样本/孔位软删。"""
    try:
        fid = str(freezer_id or "").strip()
        if not fid:
            return []
        touched: Set[str] = set()
        if old_record_rows:
            touched.update(record_samples_delete_in_tx(conn, old_record_rows))

        now = _utc_now_iso()
        for target in ("bacterial", "viral"):
            base_ver = _safe_get_remote_version(conn, target, "freezers", fid)
            outbox_store.enqueue_outbox_event(
                target,
                "freezers",
                fid,
                "delete",
                base_sync_version=base_ver,
                payload={"id": fid, "deleted_at": now, "updated_at": now},
                conn=conn,
            )
            touched.add(target)
        return [t for t in ("bacterial", "viral") if t in touched]
    except Exception as exc:
        logger.warning("写入 freezers delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_genus_rule_upsert_in_tx(
    conn: sqlite3.Connection,
    rule_row: Mapping[str, Any],
) -> List[str]:
    """在同事务内写入细菌/噬菌体属码规则 upsert 事件。"""
    try:
        code = str(rule_row.get("genus_code") or "").strip().upper()
        if not code:
            return []
        is_viral = row_mapper._is_viral_genus_rule(dict(rule_row))
        target = "viral" if is_viral else "bacterial"
        table_name = "viral_genus_rules" if is_viral else "bacterial_genus_rules"
        now = _utc_now_iso()
        created_at = str(rule_row.get("created_at") or now)
        updated_at = str(rule_row.get("updated_at") or created_at)
        base_ver = _safe_get_remote_version(conn, target, table_name, code)
        payload = {
            "genus_code": code,
            "genus_cn": str(rule_row.get("genus_cn") or ""),
            "genus_latin": str(rule_row.get("genus_latin") or ""),
            "sheet_name": str(rule_row.get("sheet_name") or ""),
            "is_builtin": int(rule_row.get("is_builtin") or 0),
            "notes": str(rule_row.get("notes") or ""),
            "sync_version": base_ver,
            "created_at": created_at,
            "updated_at": updated_at,
            "deleted_at": None,
        }
        outbox_store.enqueue_outbox_event(
            target,
            table_name,
            code,
            "upsert",
            base_sync_version=base_ver,
            payload=payload,
            conn=conn,
        )
        return [target]
    except Exception as exc:
        logger.warning("写入 genus_rules upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def _infer_batch_targets(conn: sqlite3.Connection, batch_id: str) -> List[str]:
    targets: List[str] = []
    try:
        rows = conn.execute(
            "SELECT sample_code, record_id, genus_code FROM preservation_batch_items WHERE batch_id = ?",
            (batch_id,),
        ).fetchall()
    except Exception:
        rows = []
    sample_targets, _, _, _ = _fetch_sample_lookup_maps(conn)
    for row in rows:
        scode = str(row[0] or "").strip().upper()
        target = sample_targets.get(str(row[1] or ""))
        if target is None:
            target = "viral" if _SAMPLE_CODE_PHAGE_PREFIX_RE.match(scode) else None
            if target is None:
                try:
                    target = (
                        "viral"
                        if row_mapper._is_viral_genus_rule(
                            {"genus_code": row[2], "sheet_name": "", "notes": "", "genus_cn": "", "genus_latin": ""}
                        )
                        else "bacterial"
                    )
                except Exception:
                    target = "bacterial"
        if target and target not in targets:
            targets.append(target)
    return targets


def record_preservation_batch_upsert_in_tx(
    conn: sqlite3.Connection,
    batch_row: Mapping[str, Any],
    *,
    targets: Optional[Sequence[str]] = None,
) -> List[str]:
    """在本地事务内写入保藏批次主表 upsert 事件。"""
    try:
        batch_id = str(batch_row.get("id") or "").strip()
        if not batch_id:
            return []
        resolved_targets = list(targets or _infer_batch_targets(conn, batch_id))
        if not resolved_targets:
            resolved_targets = ["bacterial", "viral"]
        now = _utc_now_iso()
        created_at = str(batch_row.get("created_at") or now)
        updated_at = str(batch_row.get("updated_at") or created_at)
        touched: List[str] = []
        for target in resolved_targets:
            norm_target = _normalize_target(target)
            if norm_target is None:
                continue
            base_ver = _safe_get_remote_version(conn, norm_target, "preservation_batches", batch_id)
            outbox_store.enqueue_outbox_event(
                norm_target,
                "preservation_batches",
                batch_id,
                "upsert",
                base_sync_version=base_ver,
                payload={
                    "id": batch_id,
                    "device_id": str(batch_row.get("device_id") or ""),
                    "connector_id": batch_row.get("connector_id"),
                    "source_module": str(batch_row.get("source_module") or ""),
                    "status": str(batch_row.get("status") or ""),
                    "total_items": int(batch_row.get("total_items") or 0),
                    "synced_items": int(batch_row.get("synced_items") or 0),
                    "failed_items": int(batch_row.get("failed_items") or 0),
                    "print_status": str(batch_row.get("print_status") or "pending"),
                    "remote_error": batch_row.get("remote_error"),
                    "tsv_by_sheet_json": batch_row.get("tsv_by_sheet_json"),
                    "sync_version": base_ver,
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "deleted_at": None,
                },
                conn=conn,
            )
            if norm_target not in touched:
                touched.append(norm_target)
        return touched
    except Exception as exc:
        logger.warning("写入 preservation_batches upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_preservation_batch_delete_in_tx(
    conn: sqlite3.Connection,
    batch_id: str,
    *,
    targets: Optional[Sequence[str]] = None,
) -> List[str]:
    """在本地事务内写入保藏批次主表软删墓碑。"""
    try:
        batch_id = str(batch_id or "").strip()
        if not batch_id:
            return []
        resolved_targets = list(targets or _infer_batch_targets(conn, batch_id))
        if not resolved_targets:
            resolved_targets = ["bacterial", "viral"]
        touched: List[str] = []
        for target in resolved_targets:
            norm_target = _normalize_target(target)
            if norm_target is None:
                continue
            now = _utc_now_iso()
            base_ver = _safe_get_remote_version(conn, norm_target, "preservation_batches", batch_id)
            outbox_store.enqueue_outbox_event(
                norm_target,
                "preservation_batches",
                batch_id,
                "delete",
                base_sync_version=base_ver,
                payload={"id": batch_id, "deleted_at": now, "updated_at": now},
                conn=conn,
            )
            if norm_target not in touched:
                touched.append(norm_target)
        return touched
    except Exception as exc:
        logger.warning("写入 preservation_batches delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_preservation_batch_item_upsert_in_tx(
    conn: sqlite3.Connection,
    item_row: Mapping[str, Any],
) -> List[str]:
    """在本地事务内写入保藏批次明细 upsert 事件。"""
    try:
        item_id = str(item_row.get("id") or "").strip()
        if not item_id:
            return []
        scode = str(item_row.get("sample_code") or "").strip().upper()
        sample_targets, _, _, _ = _fetch_sample_lookup_maps(conn)
        target = sample_targets.get(str(item_row.get("record_id") or ""))
        if target is None:
            target = "viral" if _SAMPLE_CODE_PHAGE_PREFIX_RE.match(scode) else "bacterial"
        now = _utc_now_iso()
        created_at = str(item_row.get("created_at") or now)
        updated_at = str(item_row.get("updated_at") or created_at)
        base_ver = _safe_get_remote_version(conn, target, "preservation_batch_items", item_id)
        outbox_store.enqueue_outbox_event(
            target,
            "preservation_batch_items",
            item_id,
            "upsert",
            base_sync_version=base_ver,
            payload={
                "id": item_id,
                "batch_id": str(item_row.get("batch_id") or ""),
                "record_id": item_row.get("record_id"),
                "sample_code": scode,
                "source_flag": str(item_row.get("source_flag") or "-"),
                "genus_code": str(item_row.get("genus_code") or ""),
                "sheet_name": str(item_row.get("sheet_name") or ""),
                "serial_number": int(item_row.get("serial_number") or 0),
                "species_cn": str(item_row.get("species_cn") or ""),
                "species_latin": str(item_row.get("species_latin") or ""),
                "box_id": str(item_row.get("box_id") or ""),
                "position": str(item_row.get("position") or ""),
                "target_excel_row": item_row.get("target_excel_row"),
                "is_gap_fill": int(item_row.get("is_gap_fill") or 0),
                "storage_date": str(item_row.get("storage_date") or ""),
                "original_code": str(item_row.get("original_code") or ""),
                "country": str(item_row.get("country") or ""),
                "source": str(item_row.get("source") or ""),
                "host": str(item_row.get("host") or ""),
                "metadata_json": item_row.get("metadata_json"),
                "local_status": str(item_row.get("local_status") or "pending"),
                "remote_status": str(item_row.get("remote_status") or "pending"),
                "print_status": str(item_row.get("print_status") or "pending"),
                "error_message": item_row.get("error_message"),
                "sync_version": base_ver,
                "created_at": created_at,
                "updated_at": updated_at,
                "deleted_at": None,
            },
            conn=conn,
        )
        return [target]
    except Exception as exc:
        logger.warning("写入 preservation_batch_items upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_preservation_batch_item_delete_in_tx(
    conn: sqlite3.Connection,
    item_id: str,
) -> List[str]:
    """在本地事务内写入保藏批次明细软删墓碑。"""
    try:
        item_id = str(item_id or "").strip()
        if not item_id:
            return []
        sample_targets, _, _, _ = _fetch_sample_lookup_maps(conn)
        row = conn.execute(
            "SELECT record_id, sample_code FROM preservation_batch_items WHERE id = ?",
            (item_id,),
        ).fetchone()
        target = sample_targets.get(str(row[0] or "")) if row is not None else None
        if target is None and row is not None:
            target = "viral" if _SAMPLE_CODE_PHAGE_PREFIX_RE.match(str(row[1] or "").upper()) else "bacterial"
        if target is None:
            target = "bacterial"
        now = _utc_now_iso()
        base_ver = _safe_get_remote_version(conn, target, "preservation_batch_items", item_id)
        outbox_store.enqueue_outbox_event(
            target,
            "preservation_batch_items",
            item_id,
            "delete",
            base_sync_version=base_ver,
            payload={"id": item_id, "deleted_at": now, "updated_at": now},
            conn=conn,
        )
        return [target]
    except Exception as exc:
        logger.warning("写入 preservation_batch_items delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_samples_upsert_in_tx(
    conn: sqlite3.Connection,
    *,
    old_rows_by_id: Mapping[str, Mapping[str, Any]],
    new_rows: Sequence[Mapping[str, Any]],
) -> List[str]:
    """在本地业务事务内写入样本 upsert，并在挪盒/改孔时原子发出旧孔位软删事件。"""
    try:
        if not new_rows:
            return []
        _, _, bacterial_code_to_id, bacterial_id_to_code = _fetch_sample_lookup_maps(conn)
        normalized_new: List[Dict[str, Any]] = []
        for raw in new_rows:
            rec = _normalize_record_mapping(raw)
            if not rec["id"]:
                continue
            normalized_new.append(rec)
            if _classify_sample_row(rec) == "bacterial" and rec["sample_code"]:
                scode = str(rec["sample_code"]).strip()
                bacterial_code_to_id[scode] = rec["id"]
                bacterial_id_to_code[rec["id"]] = scode

        operator_name = _resolve_operator_name(conn=conn)
        touched: List[str] = []

        for rec in normalized_new:
            target = _classify_sample_row(rec)
            if target is None:
                continue
            rec_id = rec["id"]
            meta = row_mapper._parse_json_dict(rec.get("metadata"))
            new_box_id, new_slots, new_slot_pairs = _extract_slot_pairs(rec)
            payload = row_mapper._map_sample_row(
                target,
                rec,
                meta,
                new_box_id,
                new_slots,
                bacterial_code_to_id=bacterial_code_to_id,
                bacterial_id_to_code=bacterial_id_to_code,
            )
            if operator_name:
                payload["updated_by"] = operator_name

            old_raw = old_rows_by_id.get(rec_id)
            deleted_slots: List[Tuple[str, int]] = []
            if old_raw is not None:
                old_norm = _normalize_record_mapping(old_raw)
                _, _, old_slot_pairs = _extract_slot_pairs(old_norm)
                new_slot_set = set(new_slot_pairs)
                deleted_slots = [pair for pair in old_slot_pairs if pair not in new_slot_set]

            sample_table = "bacterial_samples" if target == "bacterial" else "viral_samples"
            base_ver = _safe_get_remote_version(conn, target, sample_table, rec_id)
            payload["sync_version"] = base_ver

            outbox_store.enqueue_sample_move_or_delete_with_slots(
                target,
                rec_id,
                str(payload.get("sample_code") or ""),
                deleted_slots,
                new_slots=new_slot_pairs,
                sample_operation="upsert",
                sample_payload=payload,
                base_sync_version=base_ver,
                conn=conn,
            )
            if target not in touched:
                touched.append(target)
        return touched
    except Exception as exc:
        logger.warning("写入样本 upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_samples_delete_in_tx(
    conn: sqlite3.Connection,
    old_rows: Sequence[Mapping[str, Any]],
) -> List[str]:
    """在本地业务事务内将样本物理删除转为样本与占用孔位的软删墓碑事件。"""
    try:
        if not old_rows:
            return []
        now = _utc_now_iso()
        touched: List[str] = []
        for raw in old_rows:
            rec = _normalize_record_mapping(raw)
            rec_id = rec["id"]
            if not rec_id:
                continue
            target = _classify_sample_row(rec)
            if target is None:
                continue
            sample_table = "bacterial_samples" if target == "bacterial" else "viral_samples"
            sample_code = str(rec.get("sample_code") or "")
            _, _, old_slot_pairs = _extract_slot_pairs(rec)
            base_ver = _safe_get_remote_version(conn, target, sample_table, rec_id)
            outbox_store.enqueue_sample_move_or_delete_with_slots(
                target,
                rec_id,
                sample_code,
                old_slot_pairs,
                new_slots=(),
                sample_operation="delete",
                sample_payload={
                    "id": rec_id,
                    "sample_code": sample_code,
                    "deleted_at": now,
                    "updated_at": now,
                },
                base_sync_version=base_ver,
                conn=conn,
            )
            if target not in touched:
                touched.append(target)
        return touched
    except Exception as exc:
        logger.warning("写入样本 delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def _serialize_optional_json(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        return stripped if stripped else None
    return json.dumps(raw, ensure_ascii=False)


def _has_valid_od_curve(raw_curve: Any) -> Optional[str]:
    text = _serialize_optional_json(raw_curve)
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if parsed in (None, {}, []):
        return None
    return text


def _anchor_assay_cloud_sync_id_in_tx(
    conn: sqlite3.Connection,
    local_id: str,
    cloud_id: str,
) -> None:
    if not local_id or not cloud_id:
        return
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(phage_host_assays)").fetchall()}
    if "cloud_sync_id" in cols:
        conn.execute(
            """
            UPDATE phage_host_assays
            SET cloud_sync_id = ?
            WHERE id = ? AND (cloud_sync_id IS NULL OR TRIM(cloud_sync_id) = '')
            """,
            (cloud_id, local_id),
        )


def _lookup_split_od_curve_json(conn: sqlite3.Connection, local_id: str) -> Optional[str]:
    if not local_id:
        return None
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='phage_assay_curves'"
    ).fetchone()
    if has_table is None:
        return None
    row = conn.execute(
        "SELECT od_curve_json FROM phage_assay_curves WHERE assay_id = ?",
        (local_id,),
    ).fetchone()
    if row is None:
        return None
    return _has_valid_od_curve(row[0])


def record_assay_upsert_in_tx(
    conn: sqlite3.Connection,
    assay_row: Mapping[str, Any],
) -> List[str]:
    """在同事务内写入 phage_host_assays 及关联 phage_assay_curves upsert 事件，并锚定不可变 cloud_sync_id。"""
    try:
        ext_key = str(assay_row.get("external_row_key") or "").strip()
        raw_id = str(assay_row.get("id") or "").strip()
        assay_id = row_mapper.resolve_assay_cloud_id(assay_row)
        if not assay_id:
            return []
        if raw_id and not str(assay_row.get("cloud_sync_id") or "").strip():
            _anchor_assay_cloud_sync_id_in_tx(conn, raw_id, assay_id)

        _, sample_codes, _, _ = _fetch_sample_lookup_maps(conn)
        phage_sid = str(assay_row.get("phage_sample_id") or "")
        host_sid = assay_row.get("host_strain_id")
        now = _utc_now_iso()
        created_at = str(assay_row.get("created_at") or now)
        updated_at = str(assay_row.get("updated_at") or created_at)
        base_ver = _safe_get_remote_version(conn, "viral", "phage_host_assays", assay_id)

        payload: Dict[str, Any] = {
            "id": assay_id,
            "panel_id": assay_row.get("panel_id"),
            "plate_id": assay_row.get("plate_id"),
            "well_label": assay_row.get("well_label"),
            "phage_sample_id": phage_sid,
            "phage_code": sample_codes.get(phage_sid, ""),
            "phage_name": assay_row.get("phage_name") or "",
            "host_strain_id": host_sid,
            "host_strain_code": sample_codes.get(str(host_sid or ""), ""),
            "host_name": assay_row.get("host_name") or "",
            "host_species": assay_row.get("host_species") or "",
            "assay_type": assay_row.get("assay_type") or "spot",
            "lysis_score": int(assay_row.get("lysis_score") or 0),
            "spot_grade": assay_row.get("spot_grade") or "",
            "eop": assay_row.get("eop"),
            "plaque_diameter_mm": assay_row.get("plaque_diameter_mm"),
            "halo_diameter_mm": assay_row.get("halo_diameter_mm"),
            "moi": assay_row.get("moi"),
            "replicate_index": int(assay_row.get("replicate_index") or 1),
            "growth_inhibition_pct": assay_row.get("growth_inhibition_pct"),
            "auc_ratio": assay_row.get("auc_ratio"),
            "condition_json": _serialize_optional_json(assay_row.get("condition_json")),
            "assay_date": assay_row.get("assay_date") or "",
            "assay_date_parsed": row_mapper._normalize_date_str(assay_row.get("assay_date")),
            "operator": assay_row.get("operator") or "",
            "notes": assay_row.get("notes"),
            "source_type": assay_row.get("source_type") or "manual",
            "source_connector_id": assay_row.get("source_connector_id"),
            "external_row_key": ext_key or None,
            "is_verified": 1 if assay_row.get("is_verified") is None else int(assay_row["is_verified"]),
            "synced_at": assay_row.get("synced_at"),
            "sync_version": base_ver,
            "created_at": created_at,
            "updated_at": updated_at,
            "deleted_at": None,
        }
        outbox_store.enqueue_outbox_event(
            "viral",
            "phage_host_assays",
            assay_id,
            "upsert",
            base_sync_version=base_ver,
            payload=payload,
            conn=conn,
        )

        od_curve_str = _has_valid_od_curve(assay_row.get("od_curve_json"))
        if od_curve_str is None and raw_id:
            od_curve_str = _lookup_split_od_curve_json(conn, raw_id)
        if od_curve_str is not None:
            curve_ver = _safe_get_remote_version(conn, "viral", "phage_assay_curves", assay_id)
            outbox_store.enqueue_outbox_event(
                "viral",
                "phage_assay_curves",
                assay_id,
                "upsert",
                base_sync_version=curve_ver,
                payload={
                    "assay_id": assay_id,
                    "od_curve_json": od_curve_str,
                    "sync_version": curve_ver,
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "deleted_at": None,
                },
                conn=conn,
            )
        return ["viral"]
    except Exception as exc:
        logger.warning("写入 phage_host_assays upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_assay_delete_in_tx(
    conn: sqlite3.Connection,
    assay_id: str,
    external_row_key: Optional[str] = None,
    *,
    cloud_sync_id: Optional[str] = None,
    has_od_curve: bool = False,
) -> List[str]:
    """在同事务内写入 phage_host_assays（及关联 OD 曲线）软删墓碑。"""
    try:
        anchored = str(cloud_sync_id or "").strip()
        ext_key = str(external_row_key or "").strip()
        norm_id = anchored or (row_mapper.make_assay_id(ext_key) if ext_key else str(assay_id or "").strip())
        if not norm_id:
            return []
        now = _utc_now_iso()
        base_ver = _safe_get_remote_version(conn, "viral", "phage_host_assays", norm_id)
        outbox_store.enqueue_outbox_event(
            "viral",
            "phage_host_assays",
            norm_id,
            "delete",
            base_sync_version=base_ver,
            payload={"id": norm_id, "deleted_at": now, "updated_at": now},
            conn=conn,
        )

        should_delete_curve = bool(has_od_curve)
        if not should_delete_curve:
            should_delete_curve = _lookup_split_od_curve_json(conn, str(assay_id or "").strip()) is not None
        if not should_delete_curve:
            outbox_store.ensure_outbox_schema(conn)
            ver_row = conn.execute(
                """
                SELECT 1 FROM cloud_sync_entity_versions
                WHERE db_target = 'viral' AND table_name = 'phage_assay_curves' AND entity_id = ?
                """,
                (norm_id,),
            ).fetchone()
            should_delete_curve = ver_row is not None
        if should_delete_curve:
            curve_ver = _safe_get_remote_version(conn, "viral", "phage_assay_curves", norm_id)
            outbox_store.enqueue_outbox_event(
                "viral",
                "phage_assay_curves",
                norm_id,
                "delete",
                base_sync_version=curve_ver,
                payload={"assay_id": norm_id, "deleted_at": now, "updated_at": now},
                conn=conn,
            )
        return ["viral"]
    except Exception as exc:
        logger.warning("写入 phage_host_assays delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_panel_upsert_in_tx(
    conn: sqlite3.Connection,
    panel_row: Mapping[str, Any],
) -> List[str]:
    """在同事务内写入 matching_panels upsert 事件。"""
    try:
        panel_id = str(panel_row.get("id") or "").strip()
        if not panel_id:
            return []
        now = _utc_now_iso()
        created_at = str(panel_row.get("created_at") or now)
        updated_at = str(panel_row.get("updated_at") or created_at)
        base_ver = _safe_get_remote_version(conn, "viral", "matching_panels", panel_id)
        is_archived = panel_row.get("is_local_archived")
        payload = {
            "id": panel_id,
            "name": str(panel_row.get("name") or ""),
            "description": panel_row.get("description"),
            "assay_method": panel_row.get("assay_method") or "spot",
            "default_metric": panel_row.get("default_metric") or "lysis_score",
            "default_conditions_json": _serialize_optional_json(
                panel_row.get("default_conditions_json")
            ),
            "connector_id": panel_row.get("connector_id"),
            "last_synced_at": panel_row.get("last_synced_at"),
            "is_local_archived": 1 if is_archived is None else int(is_archived),
            "experiment_code": panel_row.get("experiment_code"),
            "dish_shape": panel_row.get("dish_shape") or "square",
            "plate_capacity": int(panel_row.get("plate_capacity") or 36),
            "layout_json": _serialize_optional_json(panel_row.get("layout_json")),
            "fill_order": panel_row.get("fill_order") or "row",
            "axis": panel_row.get("axis") or "host_per_plate",
            "replicate_count": int(panel_row.get("replicate_count") or 1),
            "status": panel_row.get("status") or "draft",
            "operator": panel_row.get("operator"),
            "assay_date": panel_row.get("assay_date"),
            "sync_version": base_ver,
            "created_at": created_at,
            "updated_at": updated_at,
            "deleted_at": None,
        }
        outbox_store.enqueue_outbox_event(
            "viral",
            "matching_panels",
            panel_id,
            "upsert",
            base_sync_version=base_ver,
            payload=payload,
            conn=conn,
        )
        return ["viral"]
    except Exception as exc:
        logger.warning("写入 matching_panels upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_panel_delete_in_tx(conn: sqlite3.Connection, panel_id: str) -> List[str]:
    """在同事务内写入 matching_panels 软删墓碑。"""
    try:
        pid = str(panel_id or "").strip()
        if not pid:
            return []
        now = _utc_now_iso()
        base_ver = _safe_get_remote_version(conn, "viral", "matching_panels", pid)
        outbox_store.enqueue_outbox_event(
            "viral",
            "matching_panels",
            pid,
            "delete",
            base_sync_version=base_ver,
            payload={"id": pid, "deleted_at": now, "updated_at": now},
            conn=conn,
        )
        return ["viral"]
    except Exception as exc:
        logger.warning("写入 matching_panels delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_plate_upsert_in_tx(
    conn: sqlite3.Connection,
    plate_row: Mapping[str, Any],
) -> List[str]:
    """在同事务内写入 matching_plates upsert 事件。"""
    try:
        plate_id = str(plate_row.get("id") or "").strip()
        if not plate_id:
            return []
        now = _utc_now_iso()
        created_at = str(plate_row.get("created_at") or now)
        updated_at = str(plate_row.get("updated_at") or created_at)
        base_ver = _safe_get_remote_version(conn, "viral", "matching_plates", plate_id)
        payload = {
            "id": plate_id,
            "panel_id": str(plate_row.get("panel_id") or ""),
            "plate_no": str(plate_row.get("plate_no") or ""),
            "host_strain_id": plate_row.get("host_strain_id"),
            "host_name": str(plate_row.get("host_name") or ""),
            "host_species": plate_row.get("host_species"),
            "block_index": int(plate_row.get("block_index") or 1),
            "replicate_index": int(plate_row.get("replicate_index") or 1),
            "capacity": int(plate_row.get("capacity") or 36),
            "layout_json": _serialize_optional_json(plate_row.get("layout_json")),
            "orientation_json": _serialize_optional_json(plate_row.get("orientation_json")),
            "status": str(plate_row.get("status") or "designed"),
            "spotted_at": plate_row.get("spotted_at"),
            "read_at": plate_row.get("read_at"),
            "notes": plate_row.get("notes"),
            "layout_locked": int(plate_row.get("layout_locked") or 0),
            "sync_version": base_ver,
            "created_at": created_at,
            "updated_at": updated_at,
            "deleted_at": None,
        }
        outbox_store.enqueue_outbox_event(
            "viral",
            "matching_plates",
            plate_id,
            "upsert",
            base_sync_version=base_ver,
            payload=payload,
            conn=conn,
        )
        return ["viral"]
    except Exception as exc:
        logger.warning("写入 matching_plates upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_plate_delete_in_tx(conn: sqlite3.Connection, plate_id: str) -> List[str]:
    """在同事务内写入 matching_plates 软删墓碑。"""
    try:
        pid = str(plate_id or "").strip()
        if not pid:
            return []
        now = _utc_now_iso()
        base_ver = _safe_get_remote_version(conn, "viral", "matching_plates", pid)
        outbox_store.enqueue_outbox_event(
            "viral",
            "matching_plates",
            pid,
            "delete",
            base_sync_version=base_ver,
            payload={"id": pid, "deleted_at": now, "updated_at": now},
            conn=conn,
        )
        return ["viral"]
    except Exception as exc:
        logger.warning("写入 matching_plates delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_plate_well_upsert_in_tx(
    conn: sqlite3.Connection,
    well_row: Mapping[str, Any],
) -> List[str]:
    """在同事务内写入 matching_plate_wells upsert 事件。"""
    try:
        well_id = str(well_row.get("id") or "").strip()
        if not well_id:
            return []
        now = _utc_now_iso()
        created_at = str(well_row.get("created_at") or now)
        updated_at = str(well_row.get("updated_at") or created_at)
        base_ver = _safe_get_remote_version(conn, "viral", "matching_plate_wells", well_id)
        payload = {
            "id": well_id,
            "plate_id": str(well_row.get("plate_id") or ""),
            "well_label": str(well_row.get("well_label") or ""),
            "well_index": int(well_row.get("well_index") or 0),
            "row": well_row.get("row"),
            "col": well_row.get("col"),
            "pos_x": float(well_row.get("pos_x") or 0.0),
            "pos_y": float(well_row.get("pos_y") or 0.0),
            "phage_sample_id": well_row.get("phage_sample_id"),
            "phage_name": well_row.get("phage_name"),
            "well_status": str(well_row.get("well_status") or "normal"),
            "notes": well_row.get("notes"),
            "sync_version": base_ver,
            "created_at": created_at,
            "updated_at": updated_at,
            "deleted_at": None,
        }
        outbox_store.enqueue_outbox_event(
            "viral",
            "matching_plate_wells",
            well_id,
            "upsert",
            base_sync_version=base_ver,
            payload=payload,
            conn=conn,
        )
        return ["viral"]
    except Exception as exc:
        logger.warning("写入 matching_plate_wells upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_plate_well_delete_in_tx(conn: sqlite3.Connection, well_id: str) -> List[str]:
    """在同事务内写入 matching_plate_wells 软删墓碑。"""
    try:
        wid = str(well_id or "").strip()
        if not wid:
            return []
        now = _utc_now_iso()
        base_ver = _safe_get_remote_version(conn, "viral", "matching_plate_wells", wid)
        outbox_store.enqueue_outbox_event(
            "viral",
            "matching_plate_wells",
            wid,
            "delete",
            base_sync_version=base_ver,
            payload={"id": wid, "deleted_at": now, "updated_at": now},
            conn=conn,
        )
        return ["viral"]
    except Exception as exc:
        logger.warning("写入 matching_plate_wells delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_analysis_link_upsert_in_tx(
    conn: sqlite3.Connection,
    target: str,
    link_row: Mapping[str, Any],
    sample_code: str = "",
) -> List[str]:
    """在同事务内写入 sample_analysis_links upsert 事件。"""
    try:
        norm_target = _normalize_target(target)
        if norm_target is None:
            return []
        sample_id = str(link_row.get("sample_id") or "").strip()
        module = str(link_row.get("module") or "").strip()
        task_id = str(link_row.get("task_id") or "").strip()
        if not sample_id or not module or not task_id:
            return []

        scode = str(sample_code or "").strip()
        if not scode:
            _, sample_codes, _, _ = _fetch_sample_lookup_maps(conn)
            scode = sample_codes.get(sample_id, "")

        eid = row_mapper.make_analysis_link_id(sample_id, module, task_id)
        now = _utc_now_iso()
        created_at = str(link_row.get("created_at") or now)
        updated_at = str(link_row.get("updated_at") or created_at)
        base_ver = _safe_get_remote_version(conn, norm_target, "sample_analysis_links", eid)
        raw_path = link_row.get("result_rel_path") or link_row.get("result_path")
        payload = {
            "id": eid,
            "sample_id": sample_id,
            "sample_code": scode,
            "module": module,
            "task_id": task_id,
            "task_name": link_row.get("task_name") or "",
            "status": link_row.get("status") or "",
            "summary_json": _serialize_optional_json(link_row.get("summary_json")),
            "result_rel_path": row_mapper._sanitize_rel_path(raw_path),
            "sync_version": base_ver,
            "created_at": created_at,
            "updated_at": updated_at,
            "deleted_at": None,
        }
        outbox_store.enqueue_outbox_event(
            norm_target,
            "sample_analysis_links",
            eid,
            "upsert",
            base_sync_version=base_ver,
            payload=payload,
            conn=conn,
        )
        return [norm_target]
    except Exception as exc:
        logger.warning("写入 sample_analysis_links upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_analysis_link_delete_in_tx(
    conn: sqlite3.Connection,
    target: str,
    sample_id: str,
    module: str,
    task_id: str,
) -> List[str]:
    """在同事务内写入 sample_analysis_links 软删墓碑。"""
    try:
        norm_target = _normalize_target(target)
        if norm_target is None or not sample_id or not module or not task_id:
            return []
        eid = row_mapper.make_analysis_link_id(sample_id, module, task_id)
        now = _utc_now_iso()
        base_ver = _safe_get_remote_version(conn, norm_target, "sample_analysis_links", eid)
        outbox_store.enqueue_outbox_event(
            norm_target,
            "sample_analysis_links",
            eid,
            "delete",
            base_sync_version=base_ver,
            payload={"id": eid, "deleted_at": now, "updated_at": now},
            conn=conn,
        )
        return [norm_target]
    except Exception as exc:
        logger.warning("写入 sample_analysis_links delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_sample_batch_upsert_in_tx(
    conn: sqlite3.Connection,
    target: str,
    batch_row: Mapping[str, Any],
) -> List[str]:
    """在同事务内写入 bacterial_sample_batches / viral_sample_batches upsert 事件。"""
    try:
        norm_target = _normalize_target(target)
        if norm_target is None:
            return []
        batch_id = str(batch_row.get("id") or "").strip()
        if not batch_id:
            return []
        table_name = "bacterial_sample_batches" if norm_target == "bacterial" else "viral_sample_batches"
        default_unit = "CFU/mL" if norm_target == "bacterial" else "PFU/mL"
        default_temp = "-80℃" if norm_target == "bacterial" else "4℃"
        now = _utc_now_iso()
        created_at = str(batch_row.get("created_at") or now)
        updated_at = str(batch_row.get("updated_at") or created_at)
        base_ver = _safe_get_remote_version(conn, norm_target, table_name, batch_id)
        payload = {
            "id": batch_id,
            "sample_id": str(batch_row.get("sample_id") or ""),
            "batch_code": batch_row.get("batch_code") or "",
            "passage_number": int(batch_row.get("passage_number") or 0),
            "initial_titer": batch_row.get("initial_titer"),
            "current_titer": batch_row.get("current_titer"),
            "titer_unit": batch_row.get("titer_unit") or default_unit,
            "volume_ul": batch_row.get("volume_ul"),
            "storage_temp": batch_row.get("storage_temp") or default_temp,
            "measured_at": batch_row.get("measured_at") or "",
            "expires_at": batch_row.get("expires_at") or "",
            "notes": batch_row.get("notes"),
            "sync_version": base_ver,
            "created_at": created_at,
            "updated_at": updated_at,
            "deleted_at": None,
        }
        outbox_store.enqueue_outbox_event(
            norm_target,
            table_name,
            batch_id,
            "upsert",
            base_sync_version=base_ver,
            payload=payload,
            conn=conn,
        )
        return [norm_target]
    except Exception as exc:
        logger.warning("写入 sample_batches upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_sample_batch_delete_in_tx(
    conn: sqlite3.Connection,
    target: str,
    batch_id: str,
) -> List[str]:
    """在同事务内写入 bacterial_sample_batches / viral_sample_batches 软删墓碑。"""
    try:
        norm_target = _normalize_target(target)
        bid = str(batch_id or "").strip()
        if norm_target is None or not bid:
            return []
        table_name = "bacterial_sample_batches" if norm_target == "bacterial" else "viral_sample_batches"
        now = _utc_now_iso()
        base_ver = _safe_get_remote_version(conn, norm_target, table_name, bid)
        outbox_store.enqueue_outbox_event(
            norm_target,
            table_name,
            bid,
            "delete",
            base_sync_version=base_ver,
            payload={"id": bid, "deleted_at": now, "updated_at": now},
            conn=conn,
        )
        return [norm_target]
    except Exception as exc:
        logger.warning("写入 sample_batches delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def _resolve_sequence_target(
    conn: sqlite3.Connection,
    sample_id: str,
    sample_code: str,
) -> Optional[str]:
    sample_targets, _, _, _ = _fetch_sample_lookup_maps(conn)
    sid = str(sample_id or "").strip()
    if sid and sid in sample_targets:
        return sample_targets[sid]
    scode = str(sample_code or "").strip().upper()
    if scode:
        return "viral" if _SAMPLE_CODE_PHAGE_PREFIX_RE.match(scode) else "bacterial"
    return None


def _open_outbox_conn(outbox_db_path: Optional[Union[str, Path]]) -> sqlite3.Connection:
    target_path = (
        Path(outbox_db_path)
        if outbox_db_path is not None
        else outbox_store.DEFAULT_STRAIN_DB_PATH
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def record_sequence_upsert(
    seq_row: Mapping[str, Any],
    *,
    outbox_db_path: Optional[Union[str, Path]] = None,
) -> List[str]:
    """供独立序列库写后调用，将序列记录路由并写入 strain.db 的 sync_outbox。"""
    try:
        seq_id = str(_pick_val(seq_row, "id", default="") or "").strip()
        if not seq_id:
            return []
        sample_id = str(_pick_val(seq_row, "sample_id", "sampleId", default="") or "").strip()
        sample_code = str(_pick_val(seq_row, "sample_code", "sampleCode", default="") or "").strip()

        with closing(_open_outbox_conn(outbox_db_path)) as conn:
            target = _resolve_sequence_target(conn, sample_id, sample_code)
            if target is None:
                return []

            seq_table = "bacterial_sequences" if target == "bacterial" else "viral_sequences"
            default_seq_type = "16S" if target == "bacterial" else "Genome"
            meta = row_mapper._parse_json_dict(seq_row.get("metadata"))
            raw_seq = _pick_val(seq_row, "sequence", "sequence_text", default=None)
            seq_text = str(raw_seq) if raw_seq is not None else None
            raw_uri = str(
                meta.get("storage_uri")
                or meta.get("storageUri")
                or seq_row.get("storage_uri")
                or ""
            )
            sha256_val = str(
                meta.get("seq_sha256")
                or meta.get("seqSha256")
                or seq_row.get("seq_sha256")
                or ""
            )
            if not sha256_val and seq_text:
                sha256_val = hashlib.sha256(seq_text.encode("utf-8")).hexdigest()

            added_at = str(_pick_val(seq_row, "added_at", "addedAt", default="") or "")
            created_at = str(_pick_val(seq_row, "created_at", "createdAt", default=added_at) or _utc_now_iso())
            base_ver = _safe_get_remote_version(conn, target, seq_table, seq_id)
            raw_payload: Dict[str, Any] = {
                "id": seq_id,
                "sample_id": sample_id,
                "sample_code": sample_code,
                "seq_type": _pick_val(seq_row, "seq_type", "seqType", default=default_seq_type) or default_seq_type,
                "title": _pick_val(seq_row, "title", "name", default="") or "",
                "sequence_text": seq_text,
                "seq_len": int(_pick_val(seq_row, "seq_len", "seqLen", default=0) or 0),
                "gc_content": _pick_val(seq_row, "gc_content", "gcContent"),
                "seq_sha256": sha256_val,
                "storage_uri": row_mapper.sanitize_storage_uri(raw_uri),
                "metadata_json": json.dumps(meta, ensure_ascii=False) if meta else None,
                "sync_version": base_ver,
                "added_at": added_at,
                "created_at": created_at,
                "updated_at": created_at,
                "deleted_at": None,
            }
            normalized, err = row_mapper.validate_and_normalize_row(target, seq_table, raw_payload)
            if err is not None or normalized is None:
                logger.warning("序列 Outbox 规范化拦截 (id=%s): %s", seq_id, err)
                return []

            outbox_store.enqueue_outbox_event(
                target,
                seq_table,
                seq_id,
                "upsert",
                base_sync_version=base_ver,
                payload=normalized,
                conn=conn,
            )
            conn.commit()
            return [target]
    except Exception as exc:
        logger.warning("写入序列 upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_sequence_delete(
    seq_id: str,
    *,
    sample_id: str = "",
    sample_code: str = "",
    outbox_db_path: Optional[Union[str, Path]] = None,
) -> List[str]:
    """供独立序列库删后调用，向 strain.db 写入序列软删墓碑事件。"""
    try:
        sid = str(seq_id or "").strip()
        if not sid:
            return []
        with closing(_open_outbox_conn(outbox_db_path)) as conn:
            target = _resolve_sequence_target(conn, sample_id, sample_code)
            if target is None:
                return []
            seq_table = "bacterial_sequences" if target == "bacterial" else "viral_sequences"
            now = _utc_now_iso()
            base_ver = _safe_get_remote_version(conn, target, seq_table, sid)
            outbox_store.enqueue_outbox_event(
                target,
                seq_table,
                sid,
                "delete",
                base_sync_version=base_ver,
                payload={"id": sid, "deleted_at": now, "updated_at": now},
                conn=conn,
            )
            conn.commit()
        return [target]
    except Exception as exc:
        logger.warning("写入序列 delete Outbox 钩子失败 (已忽略): %s", exc)
        return []


def _resolve_attachment_target(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: str,
) -> Optional[str]:
    etype = str(entity_type or "").strip().lower()
    if etype in ("panel", "assay"):
        return "viral"
    if etype == "sample":
        sample_targets, _, _, _ = _fetch_sample_lookup_maps(conn)
        return sample_targets.get(str(entity_id or "").strip())
    return None


def record_attachment_upsert_in_tx(
    conn: sqlite3.Connection,
    attachment_row: Mapping[str, Any],
) -> List[str]:
    """在本地业务事务内将 biobank_attachments 新增/更新事件写入 sync_outbox。"""
    try:
        att_id = str(attachment_row.get("id") or "").strip()
        etype = str(attachment_row.get("entity_type") or "").strip().lower()
        eid = str(attachment_row.get("entity_id") or "").strip()
        if not att_id or not etype or not eid:
            return []
        target = _resolve_attachment_target(conn, etype, eid)
        if target is None:
            return []
        now = _utc_now_iso()
        created_at = str(attachment_row.get("created_at") or now)
        base_ver = _safe_get_remote_version(conn, target, "biobank_attachments", att_id)
        payload = {
            "id": att_id,
            "entity_type": etype,
            "entity_id": eid,
            "file_name": str(attachment_row.get("file_name") or ""),
            "file_ext": str(attachment_row.get("file_ext") or ""),
            "mime_type": str(attachment_row.get("mime_type") or ""),
            "size_bytes": int(attachment_row.get("size_bytes") or 0),
            "sha256": str(attachment_row.get("sha256") or ""),
            "relative_path": row_mapper._sanitize_rel_path(attachment_row.get("relative_path")),
            "storage_uri": row_mapper.sanitize_storage_uri(str(attachment_row.get("storage_uri") or "")),
            "notes": attachment_row.get("notes"),
            "sync_version": base_ver,
            "created_at": created_at,
            "updated_at": created_at,
            "deleted_at": None,
        }
        outbox_store.enqueue_outbox_event(
            target,
            "biobank_attachments",
            att_id,
            "upsert",
            base_sync_version=base_ver,
            payload=payload,
            conn=conn,
        )
        return [target]
    except Exception as exc:
        logger.warning("写入 biobank_attachments upsert Outbox 钩子失败 (已忽略): %s", exc)
        return []


def record_attachment_delete_in_tx(
    conn: sqlite3.Connection,
    attachment_row: Mapping[str, Any],
) -> List[str]:
    """在本地业务事务内将 biobank_attachments 软删墓碑写入 sync_outbox。"""
    try:
        att_id = str(attachment_row.get("id") or "").strip()
        etype = str(attachment_row.get("entity_type") or "").strip().lower()
        eid = str(attachment_row.get("entity_id") or "").strip()
        if not att_id:
            return []
        target = _resolve_attachment_target(conn, etype, eid)
        if target is None:
            return []
        now = _utc_now_iso()
        base_ver = _safe_get_remote_version(conn, target, "biobank_attachments", att_id)
        outbox_store.enqueue_outbox_event(
            target,
            "biobank_attachments",
            att_id,
            "delete",
            base_sync_version=base_ver,
            payload={"id": att_id, "deleted_at": now, "updated_at": now},
            conn=conn,
        )
        return [target]
    except Exception as exc:
        logger.warning("写入 biobank_attachments delete Outbox 钩子失败 (已忽略): %s", exc)
        return []
