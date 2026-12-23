# -*- coding: utf-8 -*-
"""
Biobank 物理冰箱坐标解析、属码架顺延匹配、事务落盘与存量认领服务。

职责：
- 统一多孔位标签归一化与逻辑盒号解析（与前端 freezerNaming.ts 对齐）；
- 构造前端物理冰箱级联选项树；
- 在预检阶段按 exact_box / rack_auto_slot / manual_rack / manual_box / logical_only 解析物理绑定并检测孔位冲突；
- 在提交事务内同步回写 freezers.structure JSON 并聚类生成 physical_tour_stops；
- 提供属码架存量无坐标记录的只读预览与原子认领。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_RANGE_SUFFIX_RE = re.compile(r"(\d{1,3})\s*[~-]\s*(\d{1,3})$")
_COMMA_LIST_SUFFIX_RE = re.compile(
    r"(?:^|[\s-])([A-Za-z]{0,2}\d{1,3}(?:\s*,\s*[A-Za-z]{0,2}\d{1,3})+)$"
)
_SINGLE_SLOT_SUFFIX_RE = re.compile(r"(?:^|[\s-])([A-Za-z]{0,2}\d{1,3})$")
_LOGICAL_BOX_SPLIT_RE = re.compile(
    r"^(.+?)-(\d{1,3}\s*[~-]\s*\d{1,3}|[A-Z]{0,2}\d{1,3}(?:\s*,\s*[A-Z]{0,2}\d{1,3})*)$"
)
_CABINET_GENUS_RE = re.compile(r"^([A-Za-z]{4}|ZJ)(?:[^A-Za-z]|$)")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_slot_label(label: str) -> str:
    """归一化单孔位标签：纯数字且小于 100 补两位前导零，非纯数字去空白转大写。"""
    raw = (label or "").strip()
    if not raw:
        return ""
    compact = re.sub(r"\s+", "", raw)
    if compact.isdigit():
        num = int(compact)
        return f"{num:02d}" if num < 100 else str(num)
    return compact.upper()


def parse_tube_slot_labels(
    position: Optional[str],
    metadata: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """解析冻存管孔位标签列表，优先读取 metadata.tubeSlots / tube_slots，否则解析 position。"""
    if isinstance(metadata, dict):
        raw_slots = metadata.get("tubeSlots") or metadata.get("tube_slots")
        if isinstance(raw_slots, list):
            normalized = [
                norm
                for item in raw_slots
                if (norm := normalize_slot_label(str(item or "")))
            ]
            if normalized:
                return normalized

    pos_text = (position or "").strip()
    if not pos_text:
        return []

    m_range = _RANGE_SUFFIX_RE.search(pos_text)
    if m_range:
        start = int(m_range.group(1))
        end = int(m_range.group(2))
        if 0 <= (end - start) <= 12:
            return [normalize_slot_label(str(num)) for num in range(start, end + 1)]

    m_list = _COMMA_LIST_SUFFIX_RE.search(pos_text)
    if m_list:
        tokens = [
            norm
            for part in m_list.group(1).split(",")
            if (norm := normalize_slot_label(part))
        ]
        if tokens:
            return tokens

    m_single = _SINGLE_SLOT_SUFFIX_RE.search(pos_text)
    if m_single:
        slot = normalize_slot_label(m_single.group(1))
        return [slot] if slot else []

    fallback = normalize_slot_label(pos_text)
    return [fallback] if fallback else []


def extract_logical_box_code(
    position: Optional[str],
    box_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    """提取完整逻辑冻存盒号（如 HJBV-AA），避免纯两位字母短盒号丢失属码前缀。"""
    meta_box = ""
    meta_genus = ""
    if isinstance(metadata, dict):
        meta_box = str(metadata.get("boxCode") or metadata.get("box_code") or "").strip().upper()
        meta_genus = str(metadata.get("genusCode") or metadata.get("genus_code") or "").strip().upper()
        if meta_box and "-" in meta_box:
            return meta_box

    pos_text = (position or "").strip().upper()
    if pos_text:
        matched = _LOGICAL_BOX_SPLIT_RE.match(pos_text)
        if matched:
            prefix = matched.group(1).strip().upper()
            if prefix:
                return prefix

    raw_box = (box_id or "").strip().upper()
    if raw_box and "-" in raw_box:
        return raw_box

    if meta_box:
        if meta_genus and re.match(r"^[A-Z]{2,3}$", meta_box):
            return f"{meta_genus}-{meta_box}"
        return meta_box

    if raw_box and meta_genus and re.match(r"^[A-Z]{2,3}$", raw_box):
        return f"{meta_genus}-{raw_box}"

    return raw_box


def _parse_shelves_json(raw_structure: Any, freezer_id: str) -> List[Dict[str, Any]]:
    if isinstance(raw_structure, list):
        return raw_structure
    if isinstance(raw_structure, dict):
        shelves = raw_structure.get("shelves")
        return shelves if isinstance(shelves, list) else []
    if not raw_structure:
        return []
    try:
        parsed = json.loads(str(raw_structure))
    except (json.JSONDecodeError, TypeError) as exc:
        logger.warning("解析冰箱 %s 的 structure JSON 失败，已降级为空结构: %s", freezer_id, exc)
        return []
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict) and isinstance(parsed.get("shelves"), list):
        return parsed["shelves"]
    return []


def load_freezers_rows(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    """从 freezers 表加载全量冰箱及解析后的 shelves 结构。"""
    rows = conn.execute(
        "SELECT id, name, model, location, structure, updated_at FROM freezers ORDER BY rowid ASC"
    ).fetchall()
    freezers: List[Dict[str, Any]] = []
    for row in rows:
        fid = str(row["id"])
        freezers.append(
            {
                "id": fid,
                "name": str(row["name"] or ""),
                "model": str(row["model"] or ""),
                "location": str(row["location"] or ""),
                "shelves": _parse_shelves_json(row["structure"], fid),
                "updated_at": row["updated_at"],
            }
        )
    return freezers


def build_freezer_binding_options(freezers: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """构造前端物理冰箱级联选择器所需的树形结构。"""
    options: List[Dict[str, Any]] = []
    for freezer in freezers:
        shelves_out: List[Dict[str, Any]] = []
        for shelf in freezer.get("shelves") or []:
            cabs_out: List[Dict[str, Any]] = []
            for cabinet in shelf.get("cabinets") or []:
                drawers_out: List[Dict[str, Any]] = []
                for drawer in cabinet.get("drawers") or []:
                    boxes_out: List[Dict[str, Any]] = []
                    for box in drawer.get("boxes") or []:
                        positions = box.get("positions") or []
                        rows = int(box.get("rows") or 10)
                        cols = int(box.get("cols") or 10)
                        occupied_count = sum(1 for pos in positions if pos.get("occupied"))
                        total_count = len(positions) if positions else (rows * cols)
                        boxes_out.append(
                            {
                                "id": str(box.get("id") or ""),
                                "name": str(box.get("name") or ""),
                                "rows": rows,
                                "cols": cols,
                                "occupied_count": occupied_count,
                                "total_count": total_count,
                            }
                        )
                    drawers_out.append(
                        {
                            "id": str(drawer.get("id") or ""),
                            "name": str(drawer.get("name") or ""),
                            "boxes": boxes_out,
                        }
                    )
                cabs_out.append(
                    {
                        "id": str(cabinet.get("id") or ""),
                        "name": str(cabinet.get("name") or ""),
                        "drawers": drawers_out,
                    }
                )
            shelves_out.append(
                {
                    "id": str(shelf.get("id") or ""),
                    "name": str(shelf.get("name") or ""),
                    "cabinets": cabs_out,
                }
            )
        options.append(
            {
                "id": str(freezer.get("id") or ""),
                "name": str(freezer.get("name") or ""),
                "model": str(freezer.get("model") or ""),
                "location": str(freezer.get("location") or ""),
                "shelves": shelves_out,
            }
        )
    return options


def _iter_cabinet_entries(freezers: Sequence[Dict[str, Any]]) -> Iterable[Dict[str, Any]]:
    for freezer in freezers:
        for shelf in freezer.get("shelves") or []:
            for cabinet in shelf.get("cabinets") or []:
                yield {
                    "freezer": freezer,
                    "shelf": shelf,
                    "cabinet": cabinet,
                    "freezer_id": str(freezer.get("id") or ""),
                    "shelf_id": str(shelf.get("id") or ""),
                    "cabinet_id": str(cabinet.get("id") or ""),
                }


def _iter_box_entries_in_cabinet(cab_entry: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    cabinet = cab_entry["cabinet"]
    for drawer in cabinet.get("drawers") or []:
        for box in drawer.get("boxes") or []:
            yield {
                **cab_entry,
                "drawer": drawer,
                "box": box,
                "drawer_id": str(drawer.get("id") or ""),
                "box_id": str(box.get("id") or ""),
                "box_key": (cab_entry["freezer_id"], str(box.get("id") or "")),
            }


def _iter_all_box_entries(freezers: Sequence[Dict[str, Any]]) -> Iterable[Dict[str, Any]]:
    for cab_entry in _iter_cabinet_entries(freezers):
        yield from _iter_box_entries_in_cabinet(cab_entry)


def _is_box_empty(
    box: Dict[str, Any],
    box_key: Tuple[str, str],
    batch_claimed_boxes: set[Tuple[str, str]],
) -> bool:
    if box_key in batch_claimed_boxes:
        return False
    positions = box.get("positions") or []
    return not any(bool(pos.get("occupied")) for pos in positions)


def _format_path_display(
    freezer_name: str,
    shelf_name: str,
    cabinet_name: str,
    drawer_name: str,
    box_name: str,
) -> str:
    return " / ".join(
        part for part in (freezer_name, shelf_name, cabinet_name, drawer_name, box_name) if part
    )


def _check_box_slot_conflicts(
    box: Dict[str, Any],
    box_key: Tuple[str, str],
    group_items: Sequence[Dict[str, Any]],
    batch_claimed_slots: Dict[Tuple[str, str], set[str]],
) -> Tuple[List[str], List[List[str]], Optional[str]]:
    """校验物理盒孔位是否存在、已被 DB 占用或同批次重复分配。"""
    pos_map: Dict[str, Dict[str, Any]] = {}
    for pos in box.get("positions") or []:
        norm = normalize_slot_label(str(pos.get("label") or ""))
        if norm:
            pos_map[norm] = pos

    claimed_set = batch_claimed_slots.setdefault(box_key, set())
    group_conflicts: List[str] = []
    per_item_conflicts: List[List[str]] = []
    missing_slot_item = False

    for item in group_items:
        slots = item["tube_slots"]
        item_bad: List[str] = []
        if not slots:
            missing_slot_item = True
        for slot in slots:
            pos_entry = pos_map.get(slot)
            if pos_entry is None or bool(pos_entry.get("occupied")) or slot in claimed_set:
                item_bad.append(slot)
                if slot not in group_conflicts:
                    group_conflicts.append(slot)
        per_item_conflicts.append(item_bad)

    if group_conflicts:
        reason = f"目标物理盒孔位冲突或缺失: {', '.join(group_conflicts)}"
        return group_conflicts, per_item_conflicts, reason
    if missing_slot_item:
        return [], per_item_conflicts, "待分配条目缺少有效孔位编号"

    for item in group_items:
        claimed_set.update(item["tube_slots"])
    return [], per_item_conflicts, None


def _is_box_name_taken(
    target_name: str,
    exclude_key: Tuple[str, str],
    all_box_names: Dict[Tuple[str, str], str],
    planned_box_names: Dict[Tuple[str, str], str],
) -> bool:
    upper_target = target_name.upper()
    for b_key, b_name in all_box_names.items():
        if b_key == exclude_key:
            continue
        effective = planned_box_names.get(b_key, b_name).upper()
        if effective == upper_target:
            return True
    return False


def _find_box_entry(
    all_boxes: Sequence[Dict[str, Any]],
    freezer_id: str,
    physical_box_id: str,
    shelf_id: Optional[str] = None,
    cabinet_id: Optional[str] = None,
    drawer_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    for entry in all_boxes:
        if entry["freezer_id"] != freezer_id or entry["box_id"] != physical_box_id:
            continue
        if shelf_id and entry["shelf_id"] != shelf_id:
            continue
        if cabinet_id and entry["cabinet_id"] != cabinet_id:
            continue
        if drawer_id and entry["drawer_id"] != drawer_id:
            continue
        return entry
    return None


def _find_cabinet_entry(
    all_cabinets: Sequence[Dict[str, Any]],
    freezer_id: str,
    shelf_id: str,
    cabinet_id: str,
) -> Optional[Dict[str, Any]]:
    for entry in all_cabinets:
        if (
            entry["freezer_id"] == freezer_id
            and entry["shelf_id"] == shelf_id
            and entry["cabinet_id"] == cabinet_id
        ):
            return entry
    return None


def _find_matching_box_in_cabinet(
    cab_entry: Dict[str, Any],
    logical_box_code: str,
    batch_claimed_boxes: set[Tuple[str, str]],
    planned_box_names: Dict[Tuple[str, str], str],
) -> Optional[Dict[str, Any]]:
    """先在目标架找逻辑同名物理盒，否则按抽屉与盒序找首个全空物理盒。"""
    upper_code = logical_box_code.upper()
    cab_boxes = list(_iter_box_entries_in_cabinet(cab_entry))
    for entry in cab_boxes:
        eff_name = planned_box_names.get(entry["box_key"], str(entry["box"].get("name") or "")).strip().upper()
        if eff_name == upper_code:
            return entry
    for entry in cab_boxes:
        if _is_box_empty(entry["box"], entry["box_key"], batch_claimed_boxes):
            return entry
    return None


def _is_genus_claimed_in_freezers(
    all_cabinets: Sequence[Dict[str, Any]],
    genus_code: str,
    planned_cabinet_names: Dict[Tuple[str, str], str],
    planned_box_names: Dict[Tuple[str, str], str],
) -> bool:
    """判定某属码是否已在任意物理冰箱中存在（同名属码架或 `<属码>-` 前缀物理盒）。"""
    if not genus_code:
        return False
    upper_genus = genus_code.upper()
    for cab_entry in all_cabinets:
        cab_key = (cab_entry["freezer_id"], cab_entry["cabinet_id"])
        cab_name = planned_cabinet_names.get(cab_key, str(cab_entry["cabinet"].get("name") or "")).strip().upper()
        if cab_name == upper_genus:
            return True
        has_prefix_box = any(
            planned_box_names.get(b["box_key"], str(b["box"].get("name") or "")).strip().upper().startswith(f"{upper_genus}-")
            for b in _iter_box_entries_in_cabinet(cab_entry)
        )
        if has_prefix_box:
            return True
    return False


def _read_manual_param(manual: Dict[str, Any], snake_key: str, camel_key: str) -> Any:
    if snake_key in manual and manual[snake_key] is not None:
        return manual[snake_key]
    return manual.get(camel_key)


def _build_unassigned_binding(
    logical_box_code: str,
    genus_code: str,
    match_mode: str,
    group_items: Sequence[Dict[str, Any]],
    *,
    freezer_id: Optional[str] = None,
    physical_conflict: bool = False,
    conflict_reason: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[List[str]]]:
    all_slots = [slot for it in group_items for slot in it["tube_slots"]]
    if conflict_reason:
        path_text = conflict_reason
    elif match_mode == "logical_only":
        path_text = "仅逻辑入库（已跳过物理冰箱）"
    elif match_mode == "pending_placement":
        path_text = "新增冻存盒（入库后进入挪盒整理待手动分配）"
    else:
        path_text = "未匹配物理冰箱（仅逻辑入库）"
    binding = {
        "logical_box_code": logical_box_code,
        "genus_code": genus_code,
        "match_mode": match_mode,
        "freezer_id": freezer_id,
        "freezer_name": None,
        "shelf_id": None,
        "shelf_name": None,
        "cabinet_id": None,
        "cabinet_name": None,
        "drawer_id": None,
        "drawer_name": None,
        "physical_box_id": None,
        "physical_box_name": None,
        "target_box_name": None,
        "will_rename_box": False,
        "will_rename_cabinet": False,
        "target_cabinet_name": None,
        "item_count": len(group_items),
        "tube_count": len(all_slots),
        "slots": all_slots,
        "physical_conflict": physical_conflict,
        "conflict_slots": [],
        "conflict_reason": conflict_reason,
        "path_display": path_text,
    }
    return binding, [[] for _ in group_items]


def _finalize_matched_binding(
    logical_box_code: str,
    genus_code: str,
    match_mode: str,
    box_entry: Dict[str, Any],
    group_items: Sequence[Dict[str, Any]],
    all_box_names: Dict[Tuple[str, str], str],
    planned_box_names: Dict[Tuple[str, str], str],
    planned_cabinet_names: Dict[Tuple[str, str], str],
    batch_claimed_boxes: set[Tuple[str, str]],
    batch_claimed_slots: Dict[Tuple[str, str], set[str]],
    *,
    rename_cabinet_to_genus: bool = False,
) -> Tuple[Dict[str, Any], List[List[str]]]:
    freezer = box_entry["freezer"]
    shelf = box_entry["shelf"]
    cabinet = box_entry["cabinet"]
    drawer = box_entry["drawer"]
    box = box_entry["box"]
    box_key = box_entry["box_key"]
    cab_key = (box_entry["freezer_id"], box_entry["cabinet_id"])

    raw_cab_name = planned_cabinet_names.get(cab_key, str(cabinet.get("name") or "")).strip()
    will_rename_cabinet = bool(
        rename_cabinet_to_genus and genus_code and raw_cab_name.upper() != genus_code.upper()
    )
    target_cabinet_name = genus_code.upper() if will_rename_cabinet else raw_cab_name
    if will_rename_cabinet:
        planned_cabinet_names[cab_key] = target_cabinet_name

    current_box_name = planned_box_names.get(box_key, str(box.get("name") or "")).strip()
    is_empty = _is_box_empty(box, box_key, batch_claimed_boxes)
    name_taken = _is_box_name_taken(logical_box_code, box_key, all_box_names, planned_box_names)
    will_rename_box = bool(
        logical_box_code
        and is_empty
        and current_box_name.upper() != logical_box_code.upper()
        and not name_taken
    )
    target_box_name = logical_box_code if will_rename_box else current_box_name
    if will_rename_box:
        planned_box_names[box_key] = target_box_name

    batch_claimed_boxes.add(box_key)
    conflict_slots, per_item_conflicts, conflict_reason = _check_box_slot_conflicts(
        box,
        box_key,
        group_items,
        batch_claimed_slots,
    )
    all_slots = [slot for it in group_items for slot in it["tube_slots"]]
    path_display = _format_path_display(
        str(freezer.get("name") or ""),
        str(shelf.get("name") or ""),
        target_cabinet_name,
        str(drawer.get("name") or ""),
        target_box_name,
    )
    binding = {
        "logical_box_code": logical_box_code,
        "genus_code": genus_code,
        "match_mode": match_mode,
        "freezer_id": box_entry["freezer_id"],
        "freezer_name": str(freezer.get("name") or ""),
        "shelf_id": box_entry["shelf_id"],
        "shelf_name": str(shelf.get("name") or ""),
        "cabinet_id": box_entry["cabinet_id"],
        "cabinet_name": str(cabinet.get("name") or ""),
        "drawer_id": box_entry["drawer_id"],
        "drawer_name": str(drawer.get("name") or ""),
        "physical_box_id": box_entry["box_id"],
        "physical_box_name": str(box.get("name") or ""),
        "target_box_name": target_box_name,
        "will_rename_box": will_rename_box,
        "will_rename_cabinet": will_rename_cabinet,
        "target_cabinet_name": target_cabinet_name,
        "item_count": len(group_items),
        "tube_count": len(all_slots),
        "slots": all_slots,
        "physical_conflict": bool(conflict_reason),
        "conflict_slots": conflict_slots,
        "conflict_reason": conflict_reason,
        "path_display": path_display,
    }
    return binding, per_item_conflicts


def _resolve_single_group(
    logical_box_code: str,
    genus_code: str,
    group_items: Sequence[Dict[str, Any]],
    manual: Dict[str, Any],
    all_cabinets: Sequence[Dict[str, Any]],
    all_boxes: Sequence[Dict[str, Any]],
    all_box_names: Dict[Tuple[str, str], str],
    planned_box_names: Dict[Tuple[str, str], str],
    planned_cabinet_names: Dict[Tuple[str, str], str],
    batch_claimed_boxes: set[Tuple[str, str]],
    batch_claimed_slots: Dict[Tuple[str, str], set[str]],
) -> Tuple[Dict[str, Any], List[List[str]]]:
    mode = str(manual.get("mode") or "auto").strip().lower()
    if mode == "logical_only":
        return _build_unassigned_binding(logical_box_code, genus_code, "logical_only", group_items)

    if mode == "box":
        fid = str(_read_manual_param(manual, "freezer_id", "freezerId") or "").strip()
        bid = str(_read_manual_param(manual, "physical_box_id", "physicalBoxId") or "").strip()
        sid = str(_read_manual_param(manual, "shelf_id", "shelfId") or "").strip() or None
        cid = str(_read_manual_param(manual, "cabinet_id", "cabinetId") or "").strip() or None
        did = str(_read_manual_param(manual, "drawer_id", "drawerId") or "").strip() or None
        box_entry = _find_box_entry(all_boxes, fid, bid, shelf_id=sid, cabinet_id=cid, drawer_id=did)
        if box_entry is None:
            return _build_unassigned_binding(
                logical_box_code,
                genus_code,
                "manual_box",
                group_items,
                freezer_id=fid or None,
                physical_conflict=True,
                conflict_reason="未找到指定的物理冻存盒",
            )
        rename_cab = bool(_read_manual_param(manual, "rename_cabinet_to_genus", "renameCabinetToGenus"))
        return _finalize_matched_binding(
            logical_box_code,
            genus_code,
            "manual_box",
            box_entry,
            group_items,
            all_box_names,
            planned_box_names,
            planned_cabinet_names,
            batch_claimed_boxes,
            batch_claimed_slots,
            rename_cabinet_to_genus=rename_cab,
        )

    if mode == "rack":
        fid = str(_read_manual_param(manual, "freezer_id", "freezerId") or "").strip()
        sid = str(_read_manual_param(manual, "shelf_id", "shelfId") or "").strip()
        cid = str(_read_manual_param(manual, "cabinet_id", "cabinetId") or "").strip()
        cab_entry = _find_cabinet_entry(all_cabinets, fid, sid, cid)
        if cab_entry is None:
            return _build_unassigned_binding(
                logical_box_code,
                genus_code,
                "manual_rack",
                group_items,
                freezer_id=fid or None,
                physical_conflict=True,
                conflict_reason="未找到指定的物理冻存架",
            )
        box_entry = _find_matching_box_in_cabinet(
            cab_entry, logical_box_code, batch_claimed_boxes, planned_box_names
        )
        if box_entry is None:
            return _build_unassigned_binding(
                logical_box_code,
                genus_code,
                "manual_rack",
                group_items,
                freezer_id=fid or None,
                physical_conflict=True,
                conflict_reason="指定冻存架中无空闲物理冻存盒",
            )
        rename_cab = bool(_read_manual_param(manual, "rename_cabinet_to_genus", "renameCabinetToGenus"))
        return _finalize_matched_binding(
            logical_box_code,
            genus_code,
            "manual_rack",
            box_entry,
            group_items,
            all_box_names,
            planned_box_names,
            planned_cabinet_names,
            batch_claimed_boxes,
            batch_claimed_slots,
            rename_cabinet_to_genus=rename_cab,
        )

    # 默认 auto 模式：1) 精确同名已有物理盒 -> 2) 已申领属新增盒进入挪盒待分配 -> 3) 未申领属未匹配
    upper_box = logical_box_code.upper()
    if upper_box:
        for box_entry in all_boxes:
            eff_name = planned_box_names.get(
                box_entry["box_key"], str(box_entry["box"].get("name") or "")
            ).strip().upper()
            if eff_name == upper_box:
                return _finalize_matched_binding(
                    logical_box_code,
                    genus_code,
                    "exact_box",
                    box_entry,
                    group_items,
                    all_box_names,
                    planned_box_names,
                    planned_cabinet_names,
                    batch_claimed_boxes,
                    batch_claimed_slots,
                )

    if _is_genus_claimed_in_freezers(
        all_cabinets,
        genus_code,
        planned_cabinet_names,
        planned_box_names,
    ):
        return _build_unassigned_binding(logical_box_code, genus_code, "pending_placement", group_items)

    return _build_unassigned_binding(logical_box_code, genus_code, "unassigned", group_items)


def resolve_physical_bindings_for_plan(
    freezers: Sequence[Dict[str, Any]],
    planned_items: Sequence[Dict[str, Any]],
    manual_bindings: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """按逻辑盒分组解析物理冰箱绑定方案并检验孔位冲突。"""
    freezer_options = build_freezer_binding_options(freezers)
    all_cabinets = list(_iter_cabinet_entries(freezers))
    all_boxes = list(_iter_all_box_entries(freezers))
    all_box_names = {entry["box_key"]: str(entry["box"].get("name") or "").strip() for entry in all_boxes}
    manual_map = {
        k.strip().upper(): v
        for k, v in (manual_bindings or {}).items()
        if isinstance(v, dict)
    }

    groups: Dict[str, List[Dict[str, Any]]] = {}
    group_genus: Dict[str, str] = {}
    prepared_items: List[Dict[str, Any]] = []
    for idx, raw_item in enumerate(planned_items):
        meta = raw_item.get("metadata") if isinstance(raw_item.get("metadata"), dict) else None
        logical_box = extract_logical_box_code(raw_item.get("position"), raw_item.get("box_id"), meta)
        if not logical_box:
            logical_box = str(raw_item.get("box_id") or "").strip().upper()
        tube_slots = parse_tube_slot_labels(raw_item.get("position"), meta)
        genus_code = str(raw_item.get("genus_code") or "").strip().upper()
        if not genus_code and "-" in logical_box:
            genus_code = logical_box.split("-", 1)[0].strip().upper()
        prepared = {
            "idx": idx,
            "logical_box_code": logical_box,
            "genus_code": genus_code,
            "tube_slots": tube_slots,
        }
        prepared_items.append(prepared)
        groups.setdefault(logical_box, []).append(prepared)
        if logical_box not in group_genus or (not group_genus[logical_box] and genus_code):
            group_genus[logical_box] = genus_code

    planned_box_names: Dict[Tuple[str, str], str] = {}
    planned_cabinet_names: Dict[Tuple[str, str], str] = {}
    batch_claimed_boxes: set[Tuple[str, str]] = set()
    batch_claimed_slots: Dict[Tuple[str, str], set[str]] = {}

    box_bindings: List[Dict[str, Any]] = []
    binding_by_box: Dict[str, Dict[str, Any]] = {}
    item_bindings: List[Optional[Dict[str, Any]]] = [None] * len(prepared_items)

    for logical_box, grp_items in groups.items():
        manual = manual_map.get(logical_box.upper(), {})
        binding, per_item_conflicts = _resolve_single_group(
            logical_box,
            group_genus.get(logical_box, ""),
            grp_items,
            manual,
            all_cabinets,
            all_boxes,
            all_box_names,
            planned_box_names,
            planned_cabinet_names,
            batch_claimed_boxes,
            batch_claimed_slots,
        )
        box_bindings.append(binding)
        binding_by_box[logical_box] = binding
        for prep, item_conflicts in zip(grp_items, per_item_conflicts):
            item_bindings[prep["idx"]] = {
                "logical_box_code": binding["logical_box_code"],
                "match_mode": binding["match_mode"],
                "freezer_id": binding["freezer_id"],
                "freezer_name": binding["freezer_name"],
                "shelf_id": binding["shelf_id"],
                "shelf_name": binding["shelf_name"],
                "cabinet_id": binding["cabinet_id"],
                "cabinet_name": binding["cabinet_name"],
                "drawer_id": binding["drawer_id"],
                "drawer_name": binding["drawer_name"],
                "physical_box_id": binding["physical_box_id"],
                "physical_box_name": binding["physical_box_name"],
                "target_box_name": binding["target_box_name"],
                "will_rename_box": binding["will_rename_box"],
                "will_rename_cabinet": binding["will_rename_cabinet"],
                "target_cabinet_name": binding["target_cabinet_name"],
                "tube_slots": prep["tube_slots"],
                "physical_conflict": binding["physical_conflict"],
                "conflict_slots": item_conflicts,
                "conflict_reason": binding["conflict_reason"],
                "path_display": binding["path_display"],
            }

    return {
        "freezer_options": freezer_options,
        "box_bindings": box_bindings,
        "binding_by_box": binding_by_box,
        "item_bindings": [b for b in item_bindings if b is not None],
    }


def build_record_slot_occupancy(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    """从 records 事实源构建 record_id -> {freezer_id, raw_box_id, box_code, tube_slots} 映射。"""
    rows = conn.execute(
        "SELECT id, freezer_id, box_id, position, metadata FROM records"
    ).fetchall()
    occupancy: Dict[str, Dict[str, Any]] = {}
    for rec in rows:
        meta = _parse_record_meta_dict(rec["metadata"])
        occupancy[str(rec["id"])] = {
            "freezer_id": str(rec["freezer_id"] or "").strip(),
            "raw_box_id": str(rec["box_id"] or "").strip(),
            "box_code": extract_logical_box_code(rec["position"], rec["box_id"], meta).upper(),
            "tube_slots": set(parse_tube_slot_labels(rec["position"], meta)),
        }
    return occupancy


def _collect_box_identity_names(box_entry: Dict[str, Any]) -> set[str]:
    """汇总物理盒可识别的逻辑名（盒名及其“架-盒”拼接形式）。"""
    box_name = str(box_entry["box"].get("name") or "").strip().upper()
    cab_name = str(box_entry["cabinet"].get("name") or "").strip().upper()
    names = {box_name}
    if box_name and cab_name:
        names.add(f"{cab_name}-{box_name}")
    names.discard("")
    return names


def _record_box_matches(record_box: str, box_names: set[str]) -> bool:
    if not record_box or not box_names:
        return True
    if record_box in box_names:
        return True
    return any(record_box.endswith(f"-{name}") for name in box_names)


def reconcile_freezer_occupancy(
    conn: sqlite3.Connection,
    freezers: List[Dict[str, Any]],
    record_slots: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, int]:
    """以 records 事实源校准 freezers.structure 中陈旧的孔位占用缓存。

    仅清理可确认失效的占用标记：
    - `sampleId` 指向的 record 已删除（孤儿占用）；
    - record 已迁出该物理盒，或已换到该盒内其他孔位。
    无 `sampleId` 的历史手工占用保持不变，以免误伤人工占位。
    清理结果直接 UPDATE 回 freezers，调用方负责 commit。
    返回 `{"cleared": 清理孔位数, "freezers": 受影响冰箱数}`。
    """
    occupancy = record_slots if record_slots is not None else build_record_slot_occupancy(conn)
    freezer_by_id = {str(f.get("id") or ""): f for f in freezers}
    dirty_freezer_ids: set[str] = set()
    cleared = 0

    for box_entry in _iter_all_box_entries(freezers):
        box = box_entry["box"]
        box_names = _collect_box_identity_names(box_entry)
        for pos in box.get("positions") or []:
            if not bool(pos.get("occupied")):
                continue
            sample_id = str(pos.get("sampleId") or "").strip()
            if not sample_id:
                continue
            record = occupancy.get(sample_id)
            slot_label = normalize_slot_label(str(pos.get("label") or ""))
            stale = record is None
            if record is not None:
                record_freezer_id = str(record.get("freezer_id") or "").strip()
                record_raw_box_id = str(record.get("raw_box_id") or "").strip()
                record_box = str(record.get("box_code") or "")
                record_tube_slots = record.get("tube_slots") or set()
                has_location_fields = "freezer_id" in record or "raw_box_id" in record
                unassigned_completely = (
                    has_location_fields
                    and not record_freezer_id
                    and not record_raw_box_id
                    and not record_box
                    and not record_tube_slots
                )
                moved_freezer = bool(record_freezer_id and record_freezer_id != box_entry["freezer_id"])
                if (
                    unassigned_completely
                    or moved_freezer
                    or not _record_box_matches(record_box, box_names)
                    or (record_tube_slots and slot_label and slot_label not in record_tube_slots)
                ):
                    stale = True
            if not stale:
                continue
            pos["occupied"] = False
            pos.pop("sampleId", None)
            cleared += 1
            dirty_freezer_ids.add(box_entry["freezer_id"])

    if cleared:
        now_iso = _utc_now_iso()
        from ..cloud_db import write_hooks

        for fid in dirty_freezer_ids:
            freezer = freezer_by_id.get(fid)
            if freezer is None:
                continue
            freezer["updated_at"] = now_iso
            conn.execute(
                "UPDATE freezers SET structure = ?, updated_at = ? WHERE id = ?",
                (json.dumps(freezer.get("shelves") or [], ensure_ascii=False), now_iso, fid),
            )
            updated_row = conn.execute(
                "SELECT id, name, model, location, structure, updated_at, created_at "
                "FROM freezers WHERE id = ?",
                (fid,),
            ).fetchone()
            if updated_row is not None:
                write_hooks.record_freezer_upsert_in_tx(conn, dict(updated_row))
    return {"cleared": cleared, "freezers": len(dirty_freezer_ids)}


def apply_physical_bindings_in_tx(
    conn: sqlite3.Connection,
    freezers: List[Dict[str, Any]],
    entries_with_bindings: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """在当前数据库事务内校验冲突、回写 freezers.structure 并生成 physical_tour_stops。"""
    for entry in entries_with_bindings:
        raw_binding = entry.get("binding")
        binding: Dict[str, Any] = raw_binding if isinstance(raw_binding, dict) else entry
        if binding.get("physical_conflict"):
            reason = binding.get("conflict_reason") or "物理冰箱孔位冲突"
            raise ValueError(f"{binding.get('logical_box_code') or ''}: {reason}".strip(": "))

    box_index: Dict[Tuple[str, str], Dict[str, Any]] = {
        box_entry["box_key"]: box_entry for box_entry in _iter_all_box_entries(freezers)
    }
    freezer_by_id = {str(f.get("id") or ""): f for f in freezers}
    dirty_freezer_ids: set[str] = set()
    stops_by_box: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for entry in entries_with_bindings:
        raw_entry_binding = entry.get("binding")
        binding: Dict[str, Any] = raw_entry_binding if isinstance(raw_entry_binding, dict) else entry
        freezer_id = str(binding.get("freezer_id") or "").strip()
        physical_box_id = str(binding.get("physical_box_id") or "").strip()
        if not freezer_id or not physical_box_id:
            continue

        box_key = (freezer_id, physical_box_id)
        box_entry = box_index.get(box_key)
        if box_entry is None:
            raise ValueError(f"物理冻存盒不存在: {freezer_id}/{physical_box_id}")

        cabinet = box_entry["cabinet"]
        box = box_entry["box"]
        if binding.get("will_rename_cabinet") and binding.get("target_cabinet_name"):
            new_cab_name = str(binding["target_cabinet_name"]).strip()
            if new_cab_name and cabinet.get("name") != new_cab_name:
                cabinet["name"] = new_cab_name
                dirty_freezer_ids.add(freezer_id)

        if binding.get("will_rename_box") and binding.get("target_box_name"):
            new_box_name = str(binding["target_box_name"]).strip()
            if new_box_name and box.get("name") != new_box_name:
                box["name"] = new_box_name
                dirty_freezer_ids.add(freezer_id)

        record_id = str(entry.get("record_id") or "").strip()
        raw_slots = entry.get("tube_slots") or binding.get("tube_slots") or []
        tube_slots = [norm for s in raw_slots if (norm := normalize_slot_label(str(s or "")))]
        if not tube_slots:
            tube_slots = parse_tube_slot_labels(entry.get("position"))

        pos_map: Dict[str, Dict[str, Any]] = {}
        for pos in box.get("positions") or []:
            norm_label = normalize_slot_label(str(pos.get("label") or ""))
            if norm_label:
                pos_map[norm_label] = pos

        for slot in tube_slots:
            pos = pos_map.get(slot)
            if pos is None:
                raise ValueError(f"物理盒 {box.get('name') or physical_box_id} 中不存在孔位 {slot}")
            if pos.get("occupied") and pos.get("sampleId") != record_id:
                raise ValueError(f"物理盒 {box.get('name') or physical_box_id} 孔位 {slot} 已被占用")
            pos["occupied"] = True
            pos["sampleId"] = record_id
            dirty_freezer_ids.add(freezer_id)

        stop = stops_by_box.get(box_key)
        if stop is None:
            new_stop: Dict[str, Any] = {
                "freezer_id": freezer_id,
                "freezer_name": str(box_entry["freezer"].get("name") or ""),
                "shelf_id": box_entry["shelf_id"],
                "shelf_name": str(box_entry["shelf"].get("name") or ""),
                "cabinet_id": box_entry["cabinet_id"],
                "cabinet_name": str(cabinet.get("name") or ""),
                "drawer_id": box_entry["drawer_id"],
                "drawer_name": str(box_entry["drawer"].get("name") or ""),
                "box_id": physical_box_id,
                "box_name": str(box.get("name") or ""),
                "slots": [],
                "items": [],
            }
            stops_by_box[box_key] = new_stop
            stop = new_stop

        stop_slots: List[str] = stop["slots"]
        stop_items: List[Dict[str, Any]] = stop["items"]
        for slot in tube_slots:
            if slot not in stop_slots:
                stop_slots.append(slot)
        stop_items.append(
            {
                "record_id": record_id,
                "sample_code": str(entry.get("sample_code") or ""),
                "species": str(entry.get("species") or ""),
                "position": str(entry.get("position") or ""),
                "tube_slots": tube_slots,
            }
        )

    now_iso = _utc_now_iso()
    for fid in dirty_freezer_ids:
        freezer = freezer_by_id.get(fid)
        if freezer is None:
            continue
        freezer["updated_at"] = now_iso
        conn.execute(
            "UPDATE freezers SET structure = ?, updated_at = ? WHERE id = ?",
            (json.dumps(freezer.get("shelves") or [], ensure_ascii=False), now_iso, fid),
        )

    return list(stops_by_box.values())


def _resolve_target_genus_for_claim(cabinet_name: str, genus_code: Optional[str]) -> str:
    explicit = (genus_code or "").strip().upper()
    if explicit:
        return explicit
    matched = _CABINET_GENUS_RE.match((cabinet_name or "").strip())
    if matched:
        return matched.group(1).upper()
    raise ValueError("无法从冻存架名称推断属码，请显式指定 genus_code")


def _parse_record_meta_dict(raw_meta: Any) -> Dict[str, Any]:
    if isinstance(raw_meta, dict):
        return dict(raw_meta)
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            loaded = json.loads(raw_meta)
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError as exc:
            logger.warning("解析记录 metadata JSON 失败，已回退为空字典: %s", exc)
    return {}


def _format_skipped_slots_warning(
    target_genus: str,
    skipped_codes: Sequence[str],
    has_claimable: bool,
) -> str:
    """生成缺少保存位置/孔位记录的直白提示文案。"""
    count = len(skipped_codes)
    if count <= 0:
        return ""
    if count == 1:
        sample_hint = skipped_codes[0]
    elif count <= 3:
        sample_hint = "、".join(skipped_codes)
    else:
        sample_hint = f"{skipped_codes[0]} ~ {skipped_codes[-1]}"
    if has_claimable:
        return (
            f"已自动跳过 {count} 株尚未登记保存位置/孔位的记录"
            f"（{sample_hint}），其余已编号孔位记录可直接认领，跳过项待补录保存位置后再行认领。"
        )
    return (
        f"属码 {target_genus} 的 {count} 株未绑定记录均尚未登记保存位置/孔位"
        f"（{sample_hint}），请先在入库表或台账补录保存位置后再认领。"
    )


def preview_claim_legacy_records(
    conn: sqlite3.Connection,
    freezer_id: str,
    shelf_id: str,
    cabinet_id: str,
    genus_code: Optional[str] = None,
    rename_cabinet: bool = False,
) -> Dict[str, Any]:
    """只读预览属码架存量无物理坐标记录的认领方案。"""
    freezers = load_freezers_rows(conn)
    all_cabinets = list(_iter_cabinet_entries(freezers))
    cab_entry = _find_cabinet_entry(all_cabinets, freezer_id, shelf_id, cabinet_id)
    if cab_entry is None:
        raise KeyError(f"未找到目标冻存架: {freezer_id}/{shelf_id}/{cabinet_id}")

    freezer = cab_entry["freezer"]
    shelf = cab_entry["shelf"]
    cabinet = cab_entry["cabinet"]
    target_genus = _resolve_target_genus_for_claim(str(cabinet.get("name") or ""), genus_code)

    rows = conn.execute(
        """
        SELECT id, name, species, sample_code, code_genus, box_id, position, metadata
        FROM records
        WHERE (freezer_id IS NULL OR TRIM(freezer_id) = '')
          AND (
            UPPER(COALESCE(code_genus, '')) = ?
            OR UPPER(COALESCE(box_id, '')) LIKE ?
            OR UPPER(COALESCE(position, '')) LIKE ?
          )
        ORDER BY COALESCE(code_serial, 999999) ASC, sample_code ASC, rowid ASC
        """,
        (target_genus, f"{target_genus}-%", f"{target_genus}-%"),
    ).fetchall()

    groups: Dict[str, List[Dict[str, Any]]] = {}
    skipped_sample_codes: List[str] = []
    claimable_record_count = 0
    for rec in rows:
        meta = _parse_record_meta_dict(rec["metadata"])
        sample_label = str(rec["sample_code"] or rec["name"] or rec["id"] or "").strip()
        tube_slots = parse_tube_slot_labels(rec["position"], meta)
        # 尚未登记保存位置/孔位的存量记录不强行分配伪盒，也不阻断同属码内已有合法孔位记录的认领
        if not tube_slots:
            skipped_sample_codes.append(sample_label)
            continue
        logical_box = extract_logical_box_code(rec["position"], rec["box_id"], meta)
        if not logical_box:
            logical_box = target_genus
        elif "-" not in logical_box and re.match(r"^[A-Z]{2,3}$", logical_box):
            logical_box = f"{target_genus}-{logical_box}"
        claimable_record_count += 1
        groups.setdefault(logical_box, []).append(
            {
                "record_id": str(rec["id"]),
                "sample_code": sample_label,
                "species": str(rec["species"] or ""),
                "position": str(rec["position"] or ""),
                "logical_box_code": logical_box,
                "tube_slots": tube_slots,
                "metadata": meta,
            }
        )

    all_boxes = list(_iter_all_box_entries(freezers))
    all_box_names = {b["box_key"]: str(b["box"].get("name") or "").strip() for b in all_boxes}
    planned_box_names: Dict[Tuple[str, str], str] = {}
    planned_cabinet_names: Dict[Tuple[str, str], str] = {}
    batch_claimed_boxes: set[Tuple[str, str]] = set()
    batch_claimed_slots: Dict[Tuple[str, str], set[str]] = {}

    box_mappings: List[Dict[str, Any]] = []
    warnings: List[str] = []
    will_rename_cabinet = (
        rename_cabinet and str(cabinet.get("name") or "").strip().upper() != target_genus
    )
    target_cabinet_name = target_genus if will_rename_cabinet else str(cabinet.get("name") or "")

    for logical_box in sorted(groups.keys()):
        grp_records = groups[logical_box]
        matched_box = _find_matching_box_in_cabinet(
            cab_entry, logical_box, batch_claimed_boxes, planned_box_names
        )
        if matched_box is None:
            reason = f"目标冻存架可用空物理盒不足，无法承接 {logical_box}"
            warnings.append(reason)
            box_mappings.append(
                {
                    "logical_box_code": logical_box,
                    "record_count": len(grp_records),
                    "tube_count": sum(len(r["tube_slots"]) for r in grp_records),
                    "physical_box_id": None,
                    "physical_box_name": None,
                    "target_box_name": None,
                    "will_rename_box": False,
                    "drawer_id": None,
                    "drawer_name": None,
                    "physical_conflict": True,
                    "conflict_slots": [],
                    "conflict_reason": reason,
                    "path_display": reason,
                    "records": grp_records,
                }
            )
            continue

        binding, _per_item = _finalize_matched_binding(
            logical_box,
            target_genus,
            "claim_legacy",
            matched_box,
            grp_records,
            all_box_names,
            planned_box_names,
            planned_cabinet_names,
            batch_claimed_boxes,
            batch_claimed_slots,
            rename_cabinet_to_genus=rename_cabinet,
        )
        if binding["physical_conflict"] and binding["conflict_reason"]:
            warnings.append(f"{logical_box}: {binding['conflict_reason']}")

        box_mappings.append(
            {
                "logical_box_code": logical_box,
                "record_count": len(grp_records),
                "tube_count": binding["tube_count"],
                "physical_box_id": binding["physical_box_id"],
                "physical_box_name": binding["physical_box_name"],
                "target_box_name": binding["target_box_name"],
                "will_rename_box": binding["will_rename_box"],
                "drawer_id": binding["drawer_id"],
                "drawer_name": binding["drawer_name"],
                "physical_conflict": binding["physical_conflict"],
                "conflict_slots": binding["conflict_slots"],
                "conflict_reason": binding["conflict_reason"],
                "path_display": binding["path_display"],
                "records": grp_records,
            }
        )

    if not rows:
        warnings.append(f"未找到属码为 {target_genus} 且尚未绑定物理冰箱的存量记录")
    elif skipped_sample_codes:
        warnings.append(
            _format_skipped_slots_warning(
                target_genus,
                skipped_sample_codes,
                has_claimable=(claimable_record_count > 0),
            )
        )

    can_commit = bool(claimable_record_count > 0) and not any(m["physical_conflict"] for m in box_mappings)
    return {
        "freezer_id": str(freezer.get("id") or ""),
        "freezer_name": str(freezer.get("name") or ""),
        "shelf_id": str(shelf.get("id") or ""),
        "shelf_name": str(shelf.get("name") or ""),
        "cabinet_id": str(cabinet.get("id") or ""),
        "cabinet_name": str(cabinet.get("name") or ""),
        "genus_code": target_genus,
        "rename_cabinet": rename_cabinet,
        "will_rename_cabinet": will_rename_cabinet,
        "target_cabinet_name": target_cabinet_name,
        "matched_record_count": claimable_record_count,
        "total_unbound_count": len(rows),
        "skipped_without_slots_count": len(skipped_sample_codes),
        "skipped_sample_codes": skipped_sample_codes[:50],
        "matched_box_count": len(box_mappings),
        "can_commit": can_commit,
        "warnings": warnings,
        "box_mappings": box_mappings,
    }


def commit_claim_legacy_records(
    conn: sqlite3.Connection,
    freezer_id: str,
    shelf_id: str,
    cabinet_id: str,
    genus_code: Optional[str] = None,
    rename_cabinet: bool = False,
) -> Dict[str, Any]:
    """在单事务内将无坐标存量菌株认领写入目标属码架并更新冰箱 structure JSON。"""
    preview = preview_claim_legacy_records(
        conn,
        freezer_id,
        shelf_id,
        cabinet_id,
        genus_code=genus_code,
        rename_cabinet=rename_cabinet,
    )
    if preview["matched_record_count"] == 0 or not preview["can_commit"]:
        msg = "; ".join(preview.get("warnings") or []) or "没有可认领的存量记录或存在物理孔位冲突"
        raise ValueError(msg)

    freezers = load_freezers_rows(conn)
    old_freezer_snapshots = {
        str(f.get("id") or ""): json.dumps(f.get("shelves") or [], ensure_ascii=False)
        for f in freezers
    }
    entries_with_bindings: List[Dict[str, Any]] = []
    claimed_record_ids: List[str] = []
    old_rows_by_id: Dict[str, Dict[str, Any]] = {}
    for mapping in preview["box_mappings"]:
        for rec in mapping["records"]:
            rid = str(rec["record_id"])
            old_row = conn.execute("SELECT * FROM records WHERE id = ?", (rid,)).fetchone()
            if old_row is not None:
                old_rows_by_id[rid] = dict(old_row)
    claimed_count = 0

    try:
        for mapping in preview["box_mappings"]:
            physical_box_id = mapping["physical_box_id"]
            drawer_id = mapping["drawer_id"]
            logical_box = mapping["logical_box_code"]
            binding_info = {
                "logical_box_code": logical_box,
                "freezer_id": preview["freezer_id"],
                "shelf_id": preview["shelf_id"],
                "cabinet_id": preview["cabinet_id"],
                "drawer_id": drawer_id,
                "physical_box_id": physical_box_id,
                "will_rename_box": mapping["will_rename_box"],
                "target_box_name": mapping["target_box_name"],
                "will_rename_cabinet": preview["will_rename_cabinet"],
                "target_cabinet_name": preview["target_cabinet_name"],
                "physical_conflict": False,
            }
            for rec in mapping["records"]:
                meta = dict(rec["metadata"])
                meta["boxCode"] = logical_box
                meta["physicalBoxId"] = physical_box_id
                meta["tubeSlots"] = rec["tube_slots"]
                conn.execute(
                    """
                    UPDATE records
                    SET freezer_id = ?, shelf_id = ?, cabinet_id = ?, drawer_id = ?,
                        box_id = ?, metadata = ?
                    WHERE id = ?
                    """,
                    (
                        preview["freezer_id"],
                        preview["shelf_id"],
                        preview["cabinet_id"],
                        drawer_id,
                        physical_box_id,
                        json.dumps(meta, ensure_ascii=False),
                        rec["record_id"],
                    ),
                )
                claimed_record_ids.append(str(rec["record_id"]))
                claimed_count += 1
                entries_with_bindings.append(
                    {
                        "record_id": rec["record_id"],
                        "sample_code": rec["sample_code"],
                        "species": rec["species"],
                        "position": rec["position"],
                        "tube_slots": rec["tube_slots"],
                        "binding": binding_info,
                    }
                )

        tour_stops = apply_physical_bindings_in_tx(conn, freezers, entries_with_bindings)
        from ..cloud_db import write_hooks

        touched_targets: List[str] = []
        if claimed_record_ids:
            placeholders = ",".join("?" for _ in claimed_record_ids)
            new_rows = [
                dict(row)
                for row in conn.execute(
                    f"SELECT * FROM records WHERE id IN ({placeholders})",
                    tuple(claimed_record_ids),
                ).fetchall()
            ]
            # 认领同时修改物理坐标与冰箱占用，需把样本与两类目标库写入 Outbox。
            for target in write_hooks.record_samples_upsert_in_tx(
                conn,
                old_rows_by_id=old_rows_by_id,
                new_rows=new_rows,
            ):
                if target not in touched_targets:
                    touched_targets.append(target)
        for freezer in freezers:
            fid = str(freezer.get("id") or "")
            current_json = json.dumps(freezer.get("shelves") or [], ensure_ascii=False)
            if current_json == old_freezer_snapshots.get(fid):
                continue
            updated_row = conn.execute(
                "SELECT id, name, model, location, structure, updated_at, created_at "
                "FROM freezers WHERE id = ?",
                (fid,),
            ).fetchone()
            if updated_row is not None:
                for target in write_hooks.record_freezer_upsert_in_tx(conn, dict(updated_row)):
                    if target not in touched_targets:
                        touched_targets.append(target)
        conn.commit()
        if touched_targets:
            write_hooks.emit_after_commit(touched_targets)
    except Exception:
        conn.rollback()
        raise

    return {
        "ok": True,
        "claimed_count": claimed_count,
        "updated_box_count": len(tour_stops),
        "skipped_without_slots_count": int(preview.get("skipped_without_slots_count") or 0),
        "physical_tour_stops": tour_stops,
    }
