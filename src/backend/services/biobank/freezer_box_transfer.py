# -*- coding: utf-8 -*-
"""
Biobank 物理冻存盒挪盒与位置互换事务引擎。

职责：
- 支持单盒或多盒批量取出并迁移到同冰箱或跨冰箱的其他物理盒槽位；
- 支持链式挪盒（如 B1->B2, B2->B3）与单盒双向互换（swap）；
- 只迁移 records 表物理外键字段（freezer_id / shelf_id / cabinet_id / drawer_id / box_id）
  与 metadata.physicalBoxId，严格保持样本逻辑孔位 position 与 metadata.boxCode 不变；
- 在单事务内同步回写所有受影响冰箱的 freezers.structure JSON 并生成 3D 巡览站点。
"""
from __future__ import annotations

import copy
import json
import logging
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .freezer_binding import (
    _format_path_display,
    _parse_record_meta_dict,
    _utc_now_iso,
    extract_logical_box_code,
    load_freezers_rows,
    normalize_slot_label,
    parse_tube_slot_labels,
)

logger = logging.getLogger(__name__)

BoxKey = Tuple[str, str, str, str, str]
UNPLACED_PREFIX = "__unplaced__"


def _box_ref_key(ref: Dict[str, Any]) -> BoxKey:
    return (
        str(ref.get("freezer_id") or "").strip(),
        str(ref.get("shelf_id") or "").strip(),
        str(ref.get("cabinet_id") or "").strip(),
        str(ref.get("drawer_id") or "").strip(),
        str(ref.get("box_id") or "").strip(),
    )


def _is_unplaced_source_ref(ref: Dict[str, Any]) -> bool:
    return not str(ref.get("freezer_id") or "").strip() and bool(
        str(ref.get("logical_box_code") or "").strip()
    )


def _extract_unplaced_box_code(ref: Dict[str, Any]) -> str:
    return str(ref.get("logical_box_code") or "").strip().upper()


def _source_ref_key(ref: Dict[str, Any]) -> BoxKey:
    if _is_unplaced_source_ref(ref):
        return (UNPLACED_PREFIX, "", "", "", _extract_unplaced_box_code(ref))
    return _box_ref_key(ref)


def _query_unplaced_logical_box_records(
    conn: sqlite3.Connection,
    logical_box_code: str,
) -> List[Dict[str, Any]]:
    """查询尚未绑定物理冰箱、但具备指定逻辑盒号与有效孔位的记录。"""
    target_code = str(logical_box_code or "").strip().upper()
    if not target_code:
        return []
    rows = conn.execute(
        """
        SELECT id, name, species, sample_code, box_id, position, metadata
        FROM records
        WHERE TRIM(COALESCE(freezer_id, '')) = ''
        ORDER BY COALESCE(code_serial, 999999) ASC, sample_code ASC, rowid ASC
        """
    ).fetchall()
    matched: List[Dict[str, Any]] = []
    for row in rows:
        meta = _parse_record_meta_dict(row["metadata"])
        logical_name = extract_logical_box_code(row["position"], row["box_id"], meta).upper()
        if logical_name != target_code:
            continue
        tube_slots = parse_tube_slot_labels(row["position"], meta)
        if not tube_slots:
            continue
        matched.append(
            {
                "record_id": str(row["id"]),
                "sample_code": str(row["sample_code"] or row["name"] or ""),
                "species": str(row["species"] or ""),
                "position": str(row["position"] or ""),
                "metadata": meta,
                "tube_slots": tube_slots,
            }
        )
    return matched


def _collect_unplaced_logical_snapshot(
    conn: sqlite3.Connection,
    logical_box_code: str,
    tgt_entry: Dict[str, Any],
) -> Dict[str, Any]:
    tgt_box = tgt_entry["box"]
    return {
        "box_name": str(logical_box_code or "").strip().upper(),
        "rows": int(tgt_box.get("rows") or 10),
        "cols": int(tgt_box.get("cols") or 10),
        "positions": _clone_cleared_positions(tgt_box),
        "records": _query_unplaced_logical_box_records(conn, logical_box_code),
    }


def _validate_unplaced_target_slots(
    src_records: Sequence[Dict[str, Any]],
    tgt_box: Dict[str, Any],
    logical_code: str,
) -> Optional[str]:
    valid_labels = {
        normalize_slot_label(str(pos.get("label") or ""))
        for pos in (tgt_box.get("positions") or [])
        if isinstance(pos, dict)
    }
    valid_labels.discard("")
    seen_slots: set[str] = set()
    for rec in src_records:
        for sl in rec["tube_slots"]:
            norm = normalize_slot_label(sl)
            if not norm:
                continue
            if valid_labels and norm not in valid_labels:
                return f"新增盒 {logical_code} 的孔位 {norm} 不在目标物理盒规格内"
            if norm in seen_slots:
                return f"新增盒 {logical_code} 内存在重复孔位 {norm}"
            seen_slots.add(norm)
    return None


def _evaluate_unplaced_move_item(
    conn: sqlite3.Connection,
    src_ref: Dict[str, Any],
    tgt_ref: Dict[str, Any],
    entries: Dict[BoxKey, Dict[str, Any]],
    physical_source_keys_in_batch: set[BoxKey],
    mode: str,
    dup_source: bool,
    dup_target: bool,
) -> Dict[str, Any]:
    logical_code = _extract_unplaced_box_code(src_ref)
    tgt_key = _box_ref_key(tgt_ref)
    tgt_entry = entries.get(tgt_key)
    source_payload: Dict[str, Any] = {
        "freezer_id": "",
        "shelf_id": "",
        "cabinet_id": "",
        "drawer_id": "",
        "box_id": "",
        "logical_box_code": logical_code,
    }
    if tgt_entry is None:
        return {
            "source": source_payload,
            "target": {
                "freezer_id": tgt_key[0],
                "shelf_id": tgt_key[1],
                "cabinet_id": tgt_key[2],
                "drawer_id": tgt_key[3],
                "box_id": tgt_key[4],
            },
            "source_box_name": logical_code,
            "target_box_name": "",
            "source_path": "新增待分配（未入冰箱）",
            "target_path": "/".join(tgt_key),
            "record_count": 0,
            "tube_count": 0,
            "target_occupied_count": 0,
            "source_reset_name": "",
            "conflict": True,
            "conflict_reason": f"未找到指定的目标冻存盒: {'/'.join(tgt_key)}",
            "is_unplaced_new": True,
        }

    src_records = _query_unplaced_logical_box_records(conn, logical_code)
    tube_count = sum(len(rec["tube_slots"]) for rec in src_records)
    tgt_occupied = int(tgt_entry["occupied_count"])
    if tgt_occupied == 0:
        tgt_records = _query_box_records(conn, tgt_entry)
        tgt_occupied = sum(max(1, len(rec["tube_slots"])) for rec in tgt_records)

    conflict_reason: Optional[str] = None
    if mode == "swap":
        conflict_reason = f"新增待分配冻存盒 {logical_code} 尚未入冰箱，不支持互换位置，请放入空槽位"
    elif dup_source:
        conflict_reason = f"同一批次内重复选择新增冻存盒 {logical_code}"
    elif dup_target:
        conflict_reason = f"同一批次内多个冻存盒指向同一个目标槽位 {tgt_entry['box_name']}"
    elif not src_records:
        conflict_reason = f"未找到待分配的新增冻存盒 {logical_code} 或缺少有效孔位"
    elif tgt_occupied > 0 and tgt_key not in physical_source_keys_in_batch:
        conflict_reason = f"目标槽位 {tgt_entry['box_name']} 已占用 {tgt_occupied} 个孔位，请选择空槽位"
    else:
        conflict_reason = _validate_unplaced_target_slots(src_records, tgt_entry["box"], logical_code)

    return {
        "source": source_payload,
        "target": _ref_dict_from_entry(tgt_entry),
        "source_box_name": logical_code,
        "target_box_name": str(tgt_entry["box_name"]),
        "source_path": "新增待分配（未入冰箱）",
        "target_path": str(tgt_entry["path_display"]),
        "record_count": len(src_records),
        "tube_count": tube_count,
        "target_occupied_count": tgt_occupied,
        "source_reset_name": "",
        "conflict": bool(conflict_reason),
        "conflict_reason": conflict_reason,
        "is_unplaced_new": True,
    }


def _index_to_box_code(idx: int) -> str:
    safe_idx = max(0, int(idx))
    high = safe_idx // 26
    low = safe_idx % 26
    return f"{chr(65 + (high % 26))}{chr(65 + low)}"


def _build_empty_positions(rows: int, cols: int) -> List[Dict[str, Any]]:
    safe_rows = max(1, int(rows or 10))
    safe_cols = max(1, int(cols or 10))
    positions: List[Dict[str, Any]] = []
    seq = 1
    for r in range(safe_rows):
        for c in range(1, safe_cols + 1):
            label = f"{seq:02d}" if seq < 100 else str(seq)
            positions.append(
                {
                    "row": r,
                    "col": c,
                    "label": label,
                    "occupied": False,
                }
            )
            seq += 1
    return positions


def _clone_cleared_positions(box: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw_positions = box.get("positions")
    if isinstance(raw_positions, list) and len(raw_positions) > 0:
        cleared: List[Dict[str, Any]] = []
        for pos in raw_positions:
            if not isinstance(pos, dict):
                continue
            item = dict(pos)
            item["occupied"] = False
            item.pop("sampleId", None)
            cleared.append(item)
        if cleared:
            return cleared
    return _build_empty_positions(
        int(box.get("rows") or 10),
        int(box.get("cols") or 10),
    )


def _pick_empty_fallback_name(
    cabinet: Dict[str, Any],
    box_index_in_cabinet: int,
    exclude_names: set[str],
) -> str:
    used_names: set[str] = {n.strip().upper() for n in exclude_names if n.strip()}
    for drw in cabinet.get("drawers") or []:
        for bx in drw.get("boxes") or []:
            nm = str(bx.get("name") or "").strip().upper()
            if nm:
                used_names.add(nm)

    preferred = _index_to_box_code(box_index_in_cabinet)
    if preferred.upper() not in used_names:
        return preferred

    offset = 0
    while offset < 676:
        candidate = _index_to_box_code(offset)
        if candidate.upper() not in used_names:
            return candidate
        offset += 1
    return preferred


def _index_box_entries(
    freezers: Sequence[Dict[str, Any]],
) -> Tuple[Dict[BoxKey, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    entries: Dict[BoxKey, Dict[str, Any]] = {}
    freezer_by_id: Dict[str, Dict[str, Any]] = {}

    for freezer in freezers:
        fid = str(freezer.get("id") or "").strip()
        fname = str(freezer.get("name") or "")
        freezer_by_id[fid] = freezer
        for shelf in freezer.get("shelves") or []:
            sid = str(shelf.get("id") or "").strip()
            sname = str(shelf.get("name") or "")
            for cabinet in shelf.get("cabinets") or []:
                cid = str(cabinet.get("id") or "").strip()
                cname = str(cabinet.get("name") or "")
                cab_box_idx = 0
                for drawer in cabinet.get("drawers") or []:
                    did = str(drawer.get("id") or "").strip()
                    dname = str(drawer.get("name") or "")
                    for box in drawer.get("boxes") or []:
                        bid = str(box.get("id") or "").strip()
                        bname = str(box.get("name") or "")
                        positions = box.get("positions") or []
                        rows = int(box.get("rows") or 10)
                        cols = int(box.get("cols") or 10)
                        occupied_count = sum(
                            1 for pos in positions if isinstance(pos, dict) and pos.get("occupied")
                        )
                        total_count = len(positions) if positions else (rows * cols)
                        key: BoxKey = (fid, sid, cid, did, bid)
                        entries[key] = {
                            "key": key,
                            "freezer": freezer,
                            "shelf": shelf,
                            "cabinet": cabinet,
                            "drawer": drawer,
                            "box": box,
                            "freezer_id": fid,
                            "shelf_id": sid,
                            "cabinet_id": cid,
                            "drawer_id": did,
                            "box_id": bid,
                            "freezer_name": fname,
                            "shelf_name": sname,
                            "cabinet_name": cname,
                            "drawer_name": dname,
                            "box_name": bname,
                            "box_index_in_cabinet": cab_box_idx,
                            "occupied_count": occupied_count,
                            "total_count": total_count,
                            "path_display": _format_path_display(
                                fname, sname, cname, dname, bname
                            ),
                        }
                        cab_box_idx += 1
    return entries, freezer_by_id


def _query_box_records(conn: sqlite3.Connection, entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    fid = str(entry["freezer_id"])
    sid = str(entry["shelf_id"])
    cid = str(entry["cabinet_id"])
    did = str(entry["drawer_id"])
    bid = str(entry["box_id"])
    bname = str(entry["box_name"] or "").strip().upper()

    rows = conn.execute(
        """
        SELECT id, name, species, sample_code, shelf_id, cabinet_id, drawer_id, box_id, position, metadata
        FROM records
        WHERE TRIM(COALESCE(freezer_id, '')) = ?
        ORDER BY COALESCE(code_serial, 999999) ASC, sample_code ASC, rowid ASC
        """,
        (fid,),
    ).fetchall()

    matched: List[Dict[str, Any]] = []
    bid_lower = bid.lower()
    for row in rows:
        meta = _parse_record_meta_dict(row["metadata"])
        raw_rec_box = str(row["box_id"] or "").strip()
        is_direct = bool(bid_lower and raw_rec_box.lower() == bid_lower)
        if not is_direct and bname:
            logical_name = extract_logical_box_code(row["position"], raw_rec_box, meta).upper()
            if logical_name != bname:
                continue
            r_sid = str(row["shelf_id"] or "").strip()
            r_cid = str(row["cabinet_id"] or "").strip()
            r_did = str(row["drawer_id"] or "").strip()
            if (r_sid and r_sid != sid) or (r_cid and r_cid != cid) or (r_did and r_did != did):
                continue
        elif not is_direct:
            continue

        tube_slots = parse_tube_slot_labels(row["position"], meta)
        matched.append(
            {
                "record_id": str(row["id"]),
                "sample_code": str(row["sample_code"] or row["name"] or ""),
                "species": str(row["species"] or ""),
                "position": str(row["position"] or ""),
                "metadata": meta,
                "tube_slots": tube_slots,
            }
        )
    return matched


def _ref_dict_from_entry(entry: Dict[str, Any]) -> Dict[str, str]:
    return {
        "freezer_id": str(entry["freezer_id"]),
        "shelf_id": str(entry["shelf_id"]),
        "cabinet_id": str(entry["cabinet_id"]),
        "drawer_id": str(entry["drawer_id"]),
        "box_id": str(entry["box_id"]),
    }


def _evaluate_move_item(
    conn: sqlite3.Connection,
    src_ref: Dict[str, Any],
    tgt_ref: Dict[str, Any],
    entries: Dict[BoxKey, Dict[str, Any]],
    source_keys_in_batch: set[BoxKey],
    mode: str,
    total_moves: int,
    assigned_reset_names: set[str],
    dup_source: bool,
    dup_target: bool,
) -> Dict[str, Any]:
    src_key = _box_ref_key(src_ref)
    tgt_key = _box_ref_key(tgt_ref)
    src_entry = entries.get(src_key)
    tgt_entry = entries.get(tgt_key)

    if src_entry is None or tgt_entry is None:
        missing_side = "源冻存盒" if src_entry is None else "目标冻存盒"
        missing_key = src_key if src_entry is None else tgt_key
        return {
            "source": {
                "freezer_id": src_key[0],
                "shelf_id": src_key[1],
                "cabinet_id": src_key[2],
                "drawer_id": src_key[3],
                "box_id": src_key[4],
            },
            "target": {
                "freezer_id": tgt_key[0],
                "shelf_id": tgt_key[1],
                "cabinet_id": tgt_key[2],
                "drawer_id": tgt_key[3],
                "box_id": tgt_key[4],
            },
            "source_box_name": src_entry["box_name"] if src_entry else "",
            "target_box_name": tgt_entry["box_name"] if tgt_entry else "",
            "source_path": src_entry["path_display"] if src_entry else "/".join(src_key),
            "target_path": tgt_entry["path_display"] if tgt_entry else "/".join(tgt_key),
            "record_count": 0,
            "tube_count": 0,
            "target_occupied_count": tgt_entry["occupied_count"] if tgt_entry else 0,
            "source_reset_name": "",
            "conflict": True,
            "conflict_reason": f"未找到指定的{missing_side}: {'/'.join(missing_key)}",
        }

    src_records = _query_box_records(conn, src_entry)
    tube_count = sum(
        len(rec["tube_slots"]) if rec["tube_slots"] else 0 for rec in src_records
    )
    if tube_count == 0 and src_entry["occupied_count"] > 0:
        tube_count = int(src_entry["occupied_count"])

    tgt_occupied = int(tgt_entry["occupied_count"])
    if tgt_occupied == 0:
        tgt_records = _query_box_records(conn, tgt_entry)
        tgt_occupied = sum(
            max(1, len(rec["tube_slots"])) for rec in tgt_records
        )

    conflict = False
    conflict_reason: Optional[str] = None
    if src_key == tgt_key:
        conflict = True
        conflict_reason = "源位置与目标位置相同"
    elif dup_source:
        conflict = True
        conflict_reason = f"同一批次内重复选择源冻存盒 {src_entry['box_name']}"
    elif dup_target:
        conflict = True
        conflict_reason = f"同一批次内多个冻存盒指向同一个目标槽位 {tgt_entry['box_name']}"
    elif mode == "move" and tgt_occupied > 0 and tgt_key not in source_keys_in_batch:
        conflict = True
        conflict_reason = (
            f"目标槽位 {tgt_entry['box_name']} 已占用 {tgt_occupied} 个孔位"
            + ("，可切换为互换位置" if total_moves == 1 else "")
        )

    reset_name = ""
    if mode == "move":
        reset_name = _pick_empty_fallback_name(
            src_entry["cabinet"],
            int(src_entry["box_index_in_cabinet"]),
            assigned_reset_names,
        )
        assigned_reset_names.add(reset_name.upper())

    return {
        "source": _ref_dict_from_entry(src_entry),
        "target": _ref_dict_from_entry(tgt_entry),
        "source_box_name": str(src_entry["box_name"]),
        "target_box_name": str(tgt_entry["box_name"]),
        "source_path": str(src_entry["path_display"]),
        "target_path": str(tgt_entry["path_display"]),
        "record_count": len(src_records),
        "tube_count": tube_count,
        "target_occupied_count": tgt_occupied,
        "source_reset_name": reset_name,
        "conflict": conflict,
        "conflict_reason": conflict_reason,
    }


def preview_move_boxes(
    conn: sqlite3.Connection,
    moves: Sequence[Dict[str, Any]],
    mode: str = "move",
) -> Dict[str, Any]:
    """只读预检单盒/多盒挪盒与互换方案，不修改数据库。"""
    normalized_mode = str(mode or "move").strip().lower()
    if normalized_mode not in {"move", "swap"}:
        raise ValueError(f"不支持的挪盒模式: {mode}")

    move_list = list(moves or [])
    if not move_list:
        raise ValueError("请至少选择一个需要移动的冻存盒")
    if normalized_mode == "swap" and len(move_list) != 1:
        raise ValueError("互换位置模式仅支持单个冻存盒与单个目标盒配对")

    freezers = load_freezers_rows(conn)
    entries, _freezer_by_id = _index_box_entries(freezers)

    source_counts: Dict[BoxKey, int] = {}
    target_counts: Dict[BoxKey, int] = {}
    physical_source_keys_in_batch: set[BoxKey] = set()
    for pair in move_list:
        src_ref = pair.get("source") or {}
        src_k = _source_ref_key(src_ref)
        tgt_k = _box_ref_key(pair.get("target") or {})
        source_counts[src_k] = source_counts.get(src_k, 0) + 1
        target_counts[tgt_k] = target_counts.get(tgt_k, 0) + 1
        if not _is_unplaced_source_ref(src_ref):
            physical_source_keys_in_batch.add(src_k)

    assigned_reset_names: set[str] = set()
    items: List[Dict[str, Any]] = []
    warnings: List[str] = []

    for pair in move_list:
        src_ref = pair.get("source") or {}
        tgt_ref = pair.get("target") or {}
        src_k = _source_ref_key(src_ref)
        tgt_k = _box_ref_key(tgt_ref)
        if _is_unplaced_source_ref(src_ref):
            item = _evaluate_unplaced_move_item(
                conn,
                src_ref,
                tgt_ref,
                entries,
                physical_source_keys_in_batch,
                normalized_mode,
                dup_source=source_counts.get(src_k, 0) > 1,
                dup_target=target_counts.get(tgt_k, 0) > 1,
            )
        else:
            item = _evaluate_move_item(
                conn,
                src_ref,
                tgt_ref,
                entries,
                physical_source_keys_in_batch,
                normalized_mode,
                len(move_list),
                assigned_reset_names,
                dup_source=source_counts.get(src_k, 0) > 1,
                dup_target=target_counts.get(tgt_k, 0) > 1,
            )
        items.append(item)
        if item["conflict"] and item["conflict_reason"]:
            warnings.append(str(item["conflict_reason"]))

    has_conflict = any(bool(it["conflict"]) for it in items)
    can_swap = False
    if (
        normalized_mode == "move"
        and len(items) == 1
        and items[0]["conflict"]
        and int(items[0]["target_occupied_count"]) > 0
        and not _is_unplaced_source_ref(items[0]["source"])
    ):
        src_k = _box_ref_key(items[0]["source"])
        tgt_k = _box_ref_key(items[0]["target"])
        can_swap = src_k != tgt_k and src_k in entries and tgt_k in entries

    return {
        "mode": normalized_mode,
        "can_commit": not has_conflict,
        "can_swap": can_swap,
        "warnings": warnings,
        "total_moved_boxes": len(items),
        "total_affected_records": sum(int(it["record_count"]) for it in items),
        "total_affected_tubes": sum(int(it["tube_count"]) for it in items),
        "items": items,
    }


def _collect_slot_snapshot(conn: sqlite3.Connection, entry: Dict[str, Any]) -> Dict[str, Any]:
    box = entry["box"]
    return {
        "box_name": str(box.get("name") or ""),
        "rows": int(box.get("rows") or 10),
        "cols": int(box.get("cols") or 10),
        "positions": copy.deepcopy(box.get("positions") or []),
        "records": _query_box_records(conn, entry),
    }


def _apply_snapshot_to_target(
    conn: sqlite3.Connection,
    snapshot: Dict[str, Any],
    tgt_entry: Dict[str, Any],
) -> Dict[str, Any]:
    tgt_box = tgt_entry["box"]
    tgt_fid = str(tgt_entry["freezer_id"])
    tgt_sid = str(tgt_entry["shelf_id"])
    tgt_cid = str(tgt_entry["cabinet_id"])
    tgt_did = str(tgt_entry["drawer_id"])
    tgt_bid = str(tgt_entry["box_id"])

    tgt_box["name"] = snapshot["box_name"]
    tgt_box["rows"] = snapshot["rows"]
    tgt_box["cols"] = snapshot["cols"]
    tgt_box["positions"] = copy.deepcopy(snapshot["positions"])

    pos_map: Dict[str, Dict[str, Any]] = {}
    for pos in tgt_box.get("positions") or []:
        if isinstance(pos, dict):
            norm = normalize_slot_label(str(pos.get("label") or ""))
            if norm:
                pos_map[norm] = pos

    records: List[Dict[str, Any]] = snapshot["records"]
    slots: List[str] = []
    tour_items: List[Dict[str, Any]] = []

    for rec in records:
        meta = dict(rec["metadata"])
        meta["physicalBoxId"] = tgt_bid
        meta.pop("pendingPhysicalPlacement", None)
        meta.pop("pending_physical_placement", None)
        if not meta.get("boxCode") and snapshot["box_name"]:
            meta["boxCode"] = snapshot["box_name"]
        if rec["tube_slots"] and not meta.get("tubeSlots"):
            meta["tubeSlots"] = list(rec["tube_slots"])
        conn.execute(
            """
            UPDATE records
            SET freezer_id = ?, shelf_id = ?, cabinet_id = ?, drawer_id = ?,
                box_id = ?, metadata = ?
            WHERE id = ?
            """,
            (
                tgt_fid,
                tgt_sid,
                tgt_cid,
                tgt_did,
                tgt_bid,
                json.dumps(meta, ensure_ascii=False),
                rec["record_id"],
            ),
        )
        for sl in rec["tube_slots"]:
            norm = normalize_slot_label(sl)
            if not norm:
                continue
            if norm not in slots:
                slots.append(norm)
            pos_entry = pos_map.get(norm)
            if pos_entry is not None:
                pos_entry["occupied"] = True
                pos_entry["sampleId"] = rec["record_id"]
        tour_items.append(
            {
                "record_id": rec["record_id"],
                "sample_code": rec["sample_code"],
                "species": rec["species"],
                "position": rec["position"],
                "tube_slots": list(rec["tube_slots"]),
            }
        )

    if not slots:
        for pos in tgt_box.get("positions") or []:
            if isinstance(pos, dict) and pos.get("occupied"):
                norm = normalize_slot_label(str(pos.get("label") or ""))
                if norm and norm not in slots:
                    slots.append(norm)

    return {
        "freezer_id": tgt_fid,
        "freezer_name": str(tgt_entry["freezer_name"]),
        "shelf_id": tgt_sid,
        "shelf_name": str(tgt_entry["shelf_name"]),
        "cabinet_id": tgt_cid,
        "cabinet_name": str(tgt_entry["cabinet_name"]),
        "drawer_id": tgt_did,
        "drawer_name": str(tgt_entry["drawer_name"]),
        "box_id": tgt_bid,
        "box_name": str(tgt_box.get("name") or ""),
        "slots": slots,
        "items": tour_items,
    }


def commit_move_boxes(
    conn: sqlite3.Connection,
    moves: Sequence[Dict[str, Any]],
    mode: str = "move",
) -> Dict[str, Any]:
    """在单事务内原子完成单盒/多盒挪盒或互换，同步更新 records 与 freezers.structure。"""
    preview = preview_move_boxes(conn, moves, mode=mode)
    if not preview["can_commit"]:
        msg = "; ".join(preview.get("warnings") or []) or "挪盒方案存在冲突，无法执行"
        raise ValueError(msg)

    from ..cloud_db import write_hooks

    normalized_mode = str(preview["mode"])
    freezers = load_freezers_rows(conn)
    entries, freezer_by_id = _index_box_entries(freezers)
    dirty_freezer_ids: set[str] = set()
    moved_summary: List[Dict[str, Any]] = []
    tour_stops: List[Dict[str, Any]] = []
    updated_record_count = 0
    touched_targets: set[str] = set()
    affected_record_ids: List[str] = []
    old_rows_by_id: Dict[str, Dict[str, Any]] = {}

    def _capture_old_records(snap: Dict[str, Any]) -> None:
        rids = [str(r["record_id"]) for r in (snap.get("records") or []) if r.get("record_id")]
        missing = [rid for rid in rids if rid not in old_rows_by_id]
        if missing:
            placeholders = ",".join("?" for _ in missing)
            for row in conn.execute(f"SELECT * FROM records WHERE id IN ({placeholders})", tuple(missing)).fetchall():
                d = dict(row)
                old_rows_by_id[str(d["id"])] = d
        for rid in rids:
            if rid not in affected_record_ids:
                affected_record_ids.append(rid)

    try:
        items = preview["items"]
        if normalized_mode == "swap":
            pair = items[0]
            src_entry = entries[_box_ref_key(pair["source"])]
            tgt_entry = entries[_box_ref_key(pair["target"])]
            src_snap = _collect_slot_snapshot(conn, src_entry)
            tgt_snap = _collect_slot_snapshot(conn, tgt_entry)
            _capture_old_records(src_snap)
            _capture_old_records(tgt_snap)

            stop_a = _apply_snapshot_to_target(conn, src_snap, tgt_entry)
            stop_b = _apply_snapshot_to_target(conn, tgt_snap, src_entry)
            updated_record_count += len(src_snap["records"]) + len(tgt_snap["records"])
            dirty_freezer_ids.update([src_entry["freezer_id"], tgt_entry["freezer_id"]])
            tour_stops.append(stop_a)
            if tgt_snap["records"] or tgt_snap["box_name"]:
                tour_stops.append(stop_b)
            moved_summary.append(
                {
                    "box_name": src_snap["box_name"],
                    "from_path": pair["source_path"],
                    "to_path": pair["target_path"],
                    "record_count": len(src_snap["records"]),
                    "swapped_with": tgt_snap["box_name"],
                }
            )
        else:
            # 第一阶段：收集所有源盒快照，避免链式挪盒时互相覆写
            snapshots: List[Tuple[Dict[str, Any], Optional[Dict[str, Any]], Dict[str, Any], Dict[str, Any]]] = []
            for pair in items:
                tgt_entry = entries[_box_ref_key(pair["target"])]
                if _is_unplaced_source_ref(pair["source"]):
                    logical_code = _extract_unplaced_box_code(pair["source"])
                    snap = _collect_unplaced_logical_snapshot(conn, logical_code, tgt_entry)
                    _capture_old_records(snap)
                    snapshots.append((pair, None, tgt_entry, snap))
                else:
                    src_entry = entries[_box_ref_key(pair["source"])]
                    snap = _collect_slot_snapshot(conn, src_entry)
                    _capture_old_records(snap)
                    snapshots.append((pair, src_entry, tgt_entry, snap))

            # 第二阶段：腾空所有物理源槽位并还原空盒默认名（新增逻辑盒无物理源槽）
            for pair, src_entry, _tgt_entry, _snap in snapshots:
                if src_entry is None:
                    continue
                src_box = src_entry["box"]
                src_box["positions"] = _clone_cleared_positions(src_box)
                if pair.get("source_reset_name"):
                    src_box["name"] = str(pair["source_reset_name"])
                dirty_freezer_ids.add(src_entry["freezer_id"])

            # 第三阶段：将快照写入目标槽位并迁移归属记录的物理坐标
            for pair, _src_entry, tgt_entry, snap in snapshots:
                stop = _apply_snapshot_to_target(conn, snap, tgt_entry)
                updated_record_count += len(snap["records"])
                dirty_freezer_ids.add(tgt_entry["freezer_id"])
                tour_stops.append(stop)
                moved_summary.append(
                    {
                        "box_name": snap["box_name"],
                        "from_path": pair["source_path"],
                        "to_path": _format_path_display(
                            str(tgt_entry["freezer_name"]),
                            str(tgt_entry["shelf_name"]),
                            str(tgt_entry["cabinet_name"]),
                            str(tgt_entry["drawer_name"]),
                            str(snap["box_name"]),
                        ),
                        "record_count": len(snap["records"]),
                    }
                )

        if affected_record_ids:
            placeholders = ",".join("?" for _ in affected_record_ids)
            new_rows = [
                dict(row)
                for row in conn.execute(
                    f"SELECT * FROM records WHERE id IN ({placeholders})",
                    tuple(affected_record_ids),
                ).fetchall()
            ]
            touched_targets.update(
                write_hooks.record_samples_upsert_in_tx(
                    conn,
                    old_rows_by_id=old_rows_by_id,
                    new_rows=new_rows,
                )
            )

        now_iso = _utc_now_iso()
        for fid in sorted(dirty_freezer_ids):
            freezer = freezer_by_id.get(fid)
            if freezer is None:
                continue
            freezer["updated_at"] = now_iso
            conn.execute(
                "UPDATE freezers SET structure = ?, updated_at = ? WHERE id = ?",
                (json.dumps(freezer.get("shelves") or [], ensure_ascii=False), now_iso, fid),
            )
            touched_targets.update(write_hooks.record_freezer_upsert_in_tx(conn, freezer))

        conn.commit()
    except Exception:
        conn.rollback()
        raise

    if touched_targets:
        write_hooks.emit_after_commit(touched_targets)

    return {
        "ok": True,
        "mode": normalized_mode,
        "moved_box_count": len(items),
        "updated_record_count": updated_record_count,
        "affected_freezer_ids": sorted(dirty_freezer_ids),
        "moved_summary": moved_summary,
        "physical_tour_stops": tour_stops,
    }
