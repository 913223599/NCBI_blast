# -*- coding: utf-8 -*-
"""配型实验「实验设计 → 板 → 点位 → 读数」领域服务。

设计要点：
- 布局（点位几何）由前端 `plateLayout.ts` 生成后整体下发，后端只做结构与容量校验，避免双份算法漂移；
- 板按 `宿主 × 分段 × 复孔` 幂等生成，已存在板保留用户已编辑的点位绑定；
- 整板读数按 `(plate_id, well_label)` 定位覆盖，不依赖模糊去重。
"""
from __future__ import annotations

import logging
import math
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .matching_store import MatchingStore

logger = logging.getLogger(__name__)

MAX_PLATE_CAPACITY = 96
MIN_PLATE_CAPACITY = 1
VALID_FILL_ORDERS = ("row", "col", "serpentine")
VALID_AXES = ("host_per_plate", "phage_per_plate")
VALID_PLATE_STATUS = ("designed", "spotted", "read", "void")
VALID_WELL_STATUS = ("normal", "void")


def _as_int(value: Any, default: int) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean_str(value: Any) -> str:
    return str(value or "").strip()


def _normalize_entries(entries: Optional[Sequence[Mapping[str, Any]]], *, id_keys: Tuple[str, ...]) -> List[Dict[str, Any]]:
    """去重并规范化宿主/噬菌体条目，保留输入顺序。"""
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for raw in entries or []:
        if not isinstance(raw, Mapping):
            continue
        name = _clean_str(raw.get("name") or raw.get("host_name") or raw.get("phage_name"))
        sample_id = ""
        for key in id_keys:
            sample_id = _clean_str(raw.get(key))
            if sample_id:
                break
        if not name and not sample_id:
            continue
        key = sample_id or f"ext:{name}"
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "id": sample_id or f"ext:{name}",
                "name": name or sample_id,
                "species": _clean_str(raw.get("species") or raw.get("host_species")),
            }
        )
    return out


def normalize_layout(layout: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """校验并规范化点位布局，返回 {shape, capacity, points[]}；非法时抛 ValueError。"""
    if not isinstance(layout, Mapping):
        raise ValueError("缺少实验板布局")
    shape = _clean_str(layout.get("shape")) or "square"
    if shape not in ("square", "round"):
        raise ValueError(f"不支持的板型: {shape}")
    raw_points = layout.get("points")
    if not isinstance(raw_points, Sequence) or not raw_points:
        raise ValueError("实验板缺少点位定义")
    if len(raw_points) > MAX_PLATE_CAPACITY:
        raise ValueError(f"单板点位数不能超过 {MAX_PLATE_CAPACITY}")

    points: List[Dict[str, Any]] = []
    seen_labels: set[str] = set()
    for idx, raw in enumerate(raw_points):
        if not isinstance(raw, Mapping):
            raise ValueError(f"第 {idx + 1} 个点位定义非法")
        label = _clean_str(raw.get("label")) or str(idx + 1)
        if label in seen_labels:
            raise ValueError(f"点位编号重复: {label}")
        seen_labels.add(label)
        raw_x = raw.get("x")
        raw_y = raw.get("y")
        if raw_x is None or raw_y is None:
            raise ValueError(f"点位 {label} 缺少有效坐标")
        try:
            x = float(raw_x)
            y = float(raw_y)
        except (TypeError, ValueError):
            raise ValueError(f"点位 {label} 缺少有效坐标") from None
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError(f"点位 {label} 坐标超出 0..1 范围")
        row = raw.get("row")
        col = raw.get("col")
        points.append(
            {
                "label": label,
                "index": _as_int(raw.get("index"), idx),
                "row": _as_int(row, -1) if row is not None else None,
                "col": _as_int(col, -1) if col is not None else None,
                "x": round(x, 6),
                "y": round(y, 6),
                "placeholder": bool(raw.get("placeholder")),
            }
        )
    result: Dict[str, Any] = {"shape": shape, "capacity": len(points), "points": points}
    raw_order = layout.get("point_order")
    if isinstance(raw_order, Sequence) and not isinstance(raw_order, str):
        seen_order: set[str] = set()
        point_order: List[str] = []
        for item in raw_order:
            label = _clean_str(item)
            if label and label in seen_labels and label not in seen_order:
                seen_order.add(label)
                point_order.append(label)
        if point_order:
            result["point_order"] = point_order
    return result


def preview_plan(
    host_count: int,
    phage_count: int,
    capacity: int,
    replicate_count: int = 1,
    axis: str = "host_per_plate",
) -> Dict[str, Any]:
    """预演实验规模：板数与点位数（不落库）。"""
    hosts = max(0, _as_int(host_count, 0))
    phages = max(0, _as_int(phage_count, 0))
    cap = max(MIN_PLATE_CAPACITY, min(MAX_PLATE_CAPACITY, _as_int(capacity, 0)))
    reps = max(1, _as_int(replicate_count, 1))
    axis_val = axis if axis in VALID_AXES else "host_per_plate"

    outer, inner = (hosts, phages) if axis_val == "host_per_plate" else (phages, hosts)
    if outer <= 0 or inner <= 0:
        return {
            "success": True,
            "axis": axis_val,
            "capacity": cap,
            "host_count": hosts,
            "phage_count": phages,
            "blocks": 0,
            "plates_per_unit": 0,
            "total_plates": 0,
            "total_wells": 0,
            "last_block_fill": 0,
            "warnings": ["宿主或噬菌体范围为空，无法生成实验板"],
        }

    blocks = math.ceil(inner / cap)
    total_plates = outer * blocks * reps
    last_fill = inner % cap or cap
    warnings: List[str] = []
    if cap > 24 and axis_val == "host_per_plate":
        warnings.append(f"单板 {cap} 个点位较密，请确认平板直径与点样间距")
    if cap > 37:
        warnings.append("圆皿单板超过 37 个点位时边缘点位间距不足，建议改用方皿")
    return {
        "success": True,
        "axis": axis_val,
        "capacity": cap,
        "host_count": hosts,
        "phage_count": phages,
        "blocks": blocks,
        "plates_per_unit": blocks,
        "total_plates": total_plates,
        "total_wells": total_plates * cap,
        "last_block_fill": last_fill,
        "empty_wells_per_plate": 0 if last_fill == cap else cap - last_fill,
        "warnings": warnings,
    }


def default_experiment_code(now: Optional[datetime] = None) -> str:
    """缺省实验短码：E{MMDD}，例如 E1209。"""
    stamp = (now or datetime.now()).strftime("%m%d")
    return f"E{stamp}"


def _host_slug(name: str, fallback_index: int) -> str:
    """板号中的宿主片段：优先用宿主编号（如 HJBV0001），并把空白/斜杠等换成短横线。"""
    cleaned = _clean_str(name)
    if not cleaned:
        return f"H{fallback_index:02d}"
    slug = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in cleaned)
    slug = slug.strip("-")
    return slug or f"H{fallback_index:02d}"


def _order_for_assignment(
    points: Sequence[Mapping[str, Any]],
    fill_order: str,
    point_order: Optional[Sequence[str]] = None,
) -> List[int]:
    """给出点位指派顺序：自定义顺序优先，其余按行优先/列优先/蛇形；圆皿无行列时退化索引序。"""
    indices = list(range(len(points)))
    has_grid = all(p.get("row") is not None and p.get("col") is not None for p in points)
    if not has_grid:
        base = sorted(indices, key=lambda i: _as_int(points[i].get("index"), i))
    elif fill_order == "col":
        base = sorted(
            indices,
            key=lambda i: (_as_int(points[i].get("col"), 0), _as_int(points[i].get("row"), 0)),
        )
    elif fill_order == "serpentine":
        base = sorted(
            indices,
            key=lambda i: (
                _as_int(points[i].get("row"), 0),
                _as_int(points[i].get("col"), 0) * (-1 if _as_int(points[i].get("row"), 0) % 2 else 1),
            ),
        )
    else:
        base = sorted(
            indices,
            key=lambda i: (_as_int(points[i].get("row"), 0), _as_int(points[i].get("col"), 0)),
        )

    if not point_order:
        return base
    position = {_clean_str(p.get("label")): i for i, p in enumerate(points)}
    ordered: List[int] = []
    seen: set[int] = set()
    for label in point_order:
        idx = position.get(_clean_str(label))
        if idx is not None and idx not in seen:
            seen.add(idx)
            ordered.append(idx)
    ordered.extend([idx for idx in base if idx not in seen])
    return ordered


def build_plate_specs(
    panel_id: str,
    hosts: Sequence[Mapping[str, Any]],
    phages: Sequence[Mapping[str, Any]],
    layout: Mapping[str, Any],
    *,
    fill_order: str = "row",
    replicate_count: int = 1,
    experiment_code: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """按 宿主 × 分段 × 复孔 生成板与点位绑定草案（一板一宿主，板上多点噬菌体）。"""
    points = list(layout.get("points") or [])
    capacity = len(points)
    if capacity == 0:
        return []
    order = _order_for_assignment(points, fill_order, layout.get("point_order"))
    placeholder_count = sum(1 for point in points if point.get("placeholder"))
    usable_capacity = max(1, capacity - placeholder_count)
    reps = max(1, _as_int(replicate_count, 1))
    code = _clean_str(experiment_code) or default_experiment_code()
    specs: List[Dict[str, Any]] = []
    used_host_slugs: set[str] = set()

    for host_idx, host in enumerate(hosts):
        base_slug = _host_slug(str(host.get("name") or ""), host_idx + 1)
        host_slug = base_slug
        suffix_num = 2
        while host_slug in used_host_slugs:
            host_slug = f"{base_slug}-{suffix_num}"
            suffix_num += 1
        used_host_slugs.add(host_slug)
        block_total = math.ceil(len(phages) / usable_capacity) if phages else 0
        for block_idx in range(block_total):
            block = list(phages)[block_idx * usable_capacity : (block_idx + 1) * usable_capacity]
            for rep in range(1, reps + 1):
                wells: List[Dict[str, Any]] = []
                cursor = 0
                for rank, idx in enumerate(order):
                    point = points[idx]
                    if point.get("placeholder"):
                        bound = None
                    else:
                        bound = block[cursor] if cursor < len(block) else None
                        cursor += 1
                    wells.append(
                        {
                            "well_label": point["label"],
                            # 读数顺序 = 应用后的点位顺序（不是原始行列 index）
                            "well_index": rank,
                            "row": point.get("row"),
                            "col": point.get("col"),
                            "pos_x": point.get("x", 0.0),
                            "pos_y": point.get("y", 0.0),
                            "phage_sample_id": bound["id"] if bound else None,
                            "phage_name": bound["name"] if bound else None,
                            "well_status": "normal",
                        }
                    )

                suffix = f"-R{rep}" if reps > 1 else ""
                plate_no = f"{code}-{host_slug}-{block_idx + 1:02d}{suffix}"
                specs.append(
                    {
                        "panel_id": panel_id,
                        "plate_no": plate_no,
                        "host_strain_id": host["id"],
                        "host_name": host["name"],
                        "host_species": host.get("species") or "",
                        "block_index": block_idx + 1,
                        "replicate_index": rep,
                        "capacity": capacity,
                        "layout": layout,
                        "status": "designed",
                        "wells": wells,
                    }
                )
    return specs


def generate_plates(store: MatchingStore, panel_id: str, payload: Mapping[str, Any]) -> Dict[str, Any]:
    """保存实验设计并幂等生成板与点位。"""
    panel = store.get_panel(panel_id)
    if panel is None:
        raise LookupError(f"配型实验不存在: {panel_id}")

    hosts = _normalize_entries(payload.get("hosts"), id_keys=("sample_id", "sampleId", "strain_id", "strainId", "id"))
    phages = _normalize_entries(payload.get("phages"), id_keys=("sample_id", "sampleId", "phage_id", "phageId", "id"))
    if not hosts or not phages:
        raise ValueError("实验必须同时包含宿主与噬菌体范围")

    layout = normalize_layout(payload.get("layout"))
    fill_order = _clean_str(payload.get("fill_order") or payload.get("fillOrder")) or "row"
    if fill_order not in VALID_FILL_ORDERS:
        raise ValueError(f"不支持的填充顺序: {fill_order}")
    axis = _clean_str(payload.get("axis")) or "host_per_plate"
    if axis not in VALID_AXES:
        raise ValueError(f"不支持的实验轴向: {axis}")
    if axis != "host_per_plate":
        raise ValueError("阶段 1 暂不支持「一噬菌体多宿主」轴向，请按一板一宿主设计")
    replicate_count = max(1, _as_int(payload.get("replicate_count", payload.get("replicateCount")), 1))
    experiment_code = _clean_str(payload.get("experiment_code") or payload.get("experimentCode")) or _clean_str(
        panel.get("experiment_code")
    ) or default_experiment_code()

    scoped_layout = {
        **layout,
        "scope": {"hosts": hosts, "phages": phages, "axis": axis},
    }
    store.upsert_panel(
        {
            "id": panel_id,
            "name": panel["name"],
            "experiment_code": experiment_code,
            "dish_shape": layout["shape"],
            "plate_capacity": layout["capacity"],
            "layout": scoped_layout,
            "fill_order": fill_order,
            "axis": axis,
            "replicate_count": replicate_count,
            "status": "designed",
            "operator": payload.get("operator") if payload.get("operator") is not None else panel.get("operator"),
            "assay_date": payload.get("assay_date")
            if payload.get("assay_date") is not None
            else panel.get("assay_date"),
        }
    )

    specs = build_plate_specs(
        panel_id,
        hosts,
        phages,
        layout,
        fill_order=fill_order,
        replicate_count=replicate_count,
        experiment_code=experiment_code,
    )
    saved_plate_ids = store.create_plates(specs, prune_panel_id=panel_id)
    plates = store.list_plates(panel_id)
    requested = len(specs)
    saved = len(saved_plate_ids)
    result: Dict[str, Any] = {
        "success": True,
        "experiment_code": experiment_code,
        "generated_plates": requested,
        "saved_plates": saved,
        "plates": plates,
        "total_assigned_wells": sum(int(p.get("assigned_count") or 0) for p in plates),
    }
    if saved < requested:
        result["warning"] = f"有 {requested - saved} 块板未落库（可能宿主重名或点位唯一约束冲突），请检查宿主编号"
    return result


def update_wells(store: MatchingStore, plate_id: str, wells: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """全量覆盖点位绑定（交换、重排、手工指派）。"""
    plate = store.get_plate(plate_id)
    if plate is None:
        raise LookupError(f"实验板不存在: {plate_id}")
    valid_labels = {str(w["well_label"]) for w in plate.get("wells") or []}
    payload_wells: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for idx, raw in enumerate(wells or []):
        if not isinstance(raw, Mapping):
            raise ValueError(f"第 {idx + 1} 个点位参数非法")
        label = _clean_str(raw.get("well_label") or raw.get("wellLabel"))
        if not label:
            raise ValueError("点位缺少编号")
        if label not in valid_labels:
            raise ValueError(f"点位 {label} 不属于当前实验板")
        if label in seen:
            raise ValueError(f"点位编号重复: {label}")
        seen.add(label)
        current = next((w for w in plate["wells"] if str(w["well_label"]) == label), None)
        raw_status = _clean_str(raw.get("well_status") or raw.get("wellStatus"))
        well_status = raw_status or str((current or {}).get("well_status") or "normal")
        if well_status not in VALID_WELL_STATUS:
            raise ValueError(f"不支持的点位状态: {well_status}")
        payload_wells.append(
            {
                "well_label": label,
                "well_index": _as_int(
                    raw.get("well_index", raw.get("wellIndex")),
                    _as_int((current or {}).get("well_index"), idx),
                ),
                "row": (current or {}).get("row"),
                "col": (current or {}).get("col"),
                "pos_x": (current or {}).get("pos_x", 0.0),
                "pos_y": (current or {}).get("pos_y", 0.0),
                "phage_sample_id": _clean_str(raw.get("phage_sample_id") or raw.get("phageSampleId")) or None,
                "phage_name": _clean_str(raw.get("phage_name") or raw.get("phageName")) or None,
                "well_status": well_status,
                "notes": raw.get("notes") if raw.get("notes") is not None else (current or {}).get("notes"),
            }
        )
    store.replace_well_bindings(plate_id, payload_wells)
    updated = store.get_plate(plate_id)
    return {"success": True, "plate": updated}


def submit_readings(store: MatchingStore, plate_id: str, readings: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """整板读数提交：按点位定位覆盖，空点位与作废板自动跳过。"""
    plate = store.get_plate(plate_id)
    if plate is None:
        raise LookupError(f"实验板不存在: {plate_id}")
    if plate.get("status") == "void":
        raise ValueError("该实验板已作废，不能提交读数")

    well_map = {str(w["well_label"]): w for w in plate.get("wells") or []}
    assay_index = store.get_plate_assay_index(plate_id)
    items: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    for raw in readings or []:
        label = _clean_str(raw.get("well_label") or raw.get("wellLabel"))
        well = well_map.get(label)
        if well is None:
            skipped.append({"well_label": label, "reason": "点位不存在"})
            continue
        if not well.get("phage_sample_id"):
            skipped.append({"well_label": label, "reason": "空孔未指派噬菌体"})
            continue
        if str(well.get("well_status") or "normal") == "void":
            skipped.append({"well_label": label, "reason": "该点位已标记异常/作废"})
            continue
        existing = assay_index.get(label)
        spot_grade_val = raw.get("spot_grade") if raw.get("spot_grade") is not None else raw.get("spotGrade")
        lysis_score_val = raw.get("lysis_score") if raw.get("lysis_score") is not None else raw.get("lysisScore")
        is_negative_spot = str(spot_grade_val or "").strip() in ("-", "") and (
            lysis_score_val is None or float(lysis_score_val) <= 0.0
        )

        # 合并 condition_json：保留原有条件字段，按本次提交更新 has_halo / is_turbid / read_timepoint
        merged_cond: Dict[str, Any] = {}
        if existing and isinstance(existing.get("condition"), dict):
            merged_cond.update(existing["condition"])
        raw_cond = raw.get("condition")
        if isinstance(raw_cond, Mapping):
            merged_cond.update(raw_cond)
        if "has_halo" in raw or "hasHalo" in raw:
            merged_cond["has_halo"] = bool(raw.get("has_halo") if "has_halo" in raw else raw.get("hasHalo"))
        if "is_turbid" in raw or "isTurbid" in raw:
            merged_cond["is_turbid"] = bool(raw.get("is_turbid") if "is_turbid" in raw else raw.get("isTurbid"))
        raw_timepoint = raw.get("read_timepoint") if "read_timepoint" in raw else raw.get("readTimepoint")
        if raw_timepoint is not None:
            cleaned_tp = str(raw_timepoint).strip()
            if cleaned_tp:
                merged_cond["read_timepoint"] = cleaned_tp
            else:
                merged_cond.pop("read_timepoint", None)
        if is_negative_spot:
            merged_cond.pop("has_halo", None)
            merged_cond.pop("is_turbid", None)

        notes_val = raw.get("notes") if "notes" in raw else (existing.get("notes") if existing else None)
        plaque_mm_val = (
            raw.get("plaque_diameter_mm")
            if "plaque_diameter_mm" in raw
            else (existing.get("plaque_diameter_mm") if existing else None)
        )
        halo_mm_val = (
            raw.get("halo_diameter_mm")
            if "halo_diameter_mm" in raw
            else (existing.get("halo_diameter_mm") if existing else None)
        )
        items.append(
            {
                "id": existing["id"] if existing else None,
                "panel_id": plate["panel_id"],
                "plate_id": plate_id,
                "well_label": label,
                "phage_sample_id": well["phage_sample_id"],
                "phage_name": well.get("phage_name"),
                "host_strain_id": plate.get("host_strain_id"),
                "host_name": plate["host_name"],
                "host_species": plate.get("host_species"),
                "assay_type": raw.get("assay_type") or "spot",
                "spot_grade": spot_grade_val,
                "lysis_score": lysis_score_val,
                "eop": raw.get("eop") if "eop" in raw else (existing.get("eop") if existing else None),
                "plaque_diameter_mm": plaque_mm_val,
                "halo_diameter_mm": halo_mm_val,
                "moi": raw.get("moi") if "moi" in raw else (existing.get("moi") if existing else None),
                "replicate_index": int(existing["replicate_index"]) if existing else int(plate.get("replicate_index") or 1),
                "assay_date": raw.get("assay_date") or raw.get("assayDate") or (existing.get("assay_date") if existing else None),
                "operator": raw.get("operator") if "operator" in raw else (existing.get("operator") if existing else None),
                "notes": notes_val,
                "condition": merged_cond if merged_cond else {},
                "source_type": "manual",
            }
        )

    if not items:
        return {
            "success": False,
            "error": "没有可提交的有效点位读数",
            "skipped": skipped,
            "plate": plate,
        }

    result = store.upsert_assays_batch(items, default_panel_id=plate["panel_id"])
    store.set_plate_status(plate_id, "read")
    logger.info("实验板 %s 读数提交：新增 %s / 更新 %s", plate_id, result.get("inserted_count"), result.get("updated_count"))
    return {
        "success": True,
        "inserted_count": result.get("inserted_count", 0),
        "updated_count": result.get("updated_count", 0),
        "skipped": skipped + list(result.get("skipped") or []),
        "items": result.get("items") or [],
        "plate": store.get_plate(plate_id),
    }


def set_plate_void(store: MatchingStore, plate_id: str, notes: Optional[str] = None) -> Dict[str, Any]:
    """整板作废：读数保留但不参与矩阵与覆盖率统计。"""
    plate = store.get_plate(plate_id)
    if plate is None:
        raise LookupError(f"实验板不存在: {plate_id}")
    store.set_plate_status(plate_id, "void", notes=notes)
    return {"success": True, "plate": store.get_plate(plate_id)}
