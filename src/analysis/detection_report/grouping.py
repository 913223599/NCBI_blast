# -*- coding: utf-8 -*-
"""样本命名、合并规划、范围冲突检测与分组应用。"""
from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional, Tuple

from .constants import infer_control_category, is_control_name

DEFAULT_NO_GROWTH_NOTE = "平板分离培养未见菌落生长，未进行 16S 测序"
GROUP_FIELDS = ("category", "pond", "phase", "label", "scope", "reason", "name")
_DEFAULT_ON_CONFLICT: Dict[str, str] = {
    "category": "待分类",
    "pond": "",
    "phase": "待确认",
    "label": "",
    "scope": "",
    "reason": "",
    "name": "",
}


def is_no_growth_group(group: Dict[str, Any]) -> bool:
    """判断样本组是否标注为平板分离培养未见菌落生长。"""
    return str(group.get("culture_result") or "") == "no_growth"


def _is_manual_empty_group(project: Dict[str, Any], gid: str, group: Dict[str, Any]) -> bool:
    has_rows = any(r.get("group") == gid for r in project.get("rows", []))
    return (not has_rows) and (bool(group.get("manual_group")) or is_no_growth_group(group))


def _validate_group_id(name: Any) -> str:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80 or any(ord(c) < 32 for c in name):
        raise ValueError("样本编号须为 1 至 80 个有效字符")
    return name.strip()


def add_no_growth_groups(
    project: Dict[str, Any],
    group_ids: List[str],
    *,
    category: str = "",
    pond: str = "",
    phase: str = "待确认",
    scope: str = "include",
    note: str = "",
) -> Tuple[Dict[str, Any], List[str]]:
    """批量补录平板分离培养未见菌落生长（未进行 16S 测序）的样本组，不伪造 16S 记录。"""
    if not isinstance(group_ids, list) or not group_ids:
        raise ValueError("请至少填写一个样本编号")
    if scope not in ("include", "exclude", "control"):
        raise ValueError("无效报告范围")
    if phase not in ("待确认", "处理前", "处理后", "不适用"):
        raise ValueError("无效处理状态")

    parsed_ids: List[str] = []
    for raw in group_ids:
        if not isinstance(raw, str):
            raise ValueError("样本编号格式无效")
        for token in re.split(r"[,，、;\n\r\t]+", raw):
            t = token.strip()
            if not t:
                continue
            clean = _validate_group_id(t)
            if clean not in parsed_ids:
                parsed_ids.append(clean)
    if not parsed_ids:
        raise ValueError("请至少填写一个有效样本编号")

    existing = project.get("groups") or {}
    duplicates = [gid for gid in parsed_ids if gid in existing]
    if duplicates:
        raise ValueError(f"样本组 {'、'.join(duplicates)} 已存在，请直接编辑或在原组关联附图")

    clean_cat = str(category or "").strip()
    if len(clean_cat) > 80 or any(ord(c) < 32 for c in clean_cat):
        raise ValueError("材料类型格式不正确或过长")
    clean_pond = str(pond or "").strip()
    if len(clean_pond) > 80 or any(ord(c) < 32 for c in clean_pond):
        raise ValueError("采样点格式不正确或过长")
    clean_note = str(note or "").strip() or DEFAULT_NO_GROWTH_NOTE
    if len(clean_note) > 300 or any(ord(c) < 32 for c in clean_note):
        raise ValueError("培养说明格式不正确或过长")

    result = copy.deepcopy(project)
    old_groups: Dict[str, Dict[str, Any]] = result.get("groups") or {}
    regular_new: List[Tuple[str, Dict[str, Any]]] = []
    control_new: List[Tuple[str, Dict[str, Any]]] = []

    for gid in parsed_ids:
        resolved_scope = scope
        resolved_cat = clean_cat or "待分类"
        resolved_phase = phase
        phase_source = ""
        if resolved_scope == "include" and is_control_name(gid):
            resolved_scope = "control"
            if not clean_cat:
                resolved_cat = infer_control_category(gid)
            resolved_phase = "不适用"
            phase_source = "auto"
        grp: Dict[str, Any] = {
            "id": gid,
            "name": "",
            "category": resolved_cat,
            "pond": clean_pond,
            "phase": resolved_phase,
            "phase_source": phase_source,
            "label": "",
            "scope": resolved_scope,
            "confirmed": False,
            "reason": "",
            "culture_result": "no_growth",
            "manual_group": True,
            "note": clean_note,
        }
        if resolved_scope == "control":
            control_new.append((gid, grp))
        else:
            regular_new.append((gid, grp))

    # 将新增常规无菌落组插入到已有质控组之前，保持报告与附图卡片顺序自然
    reordered: Dict[str, Dict[str, Any]] = {}
    inserted_regular = False
    for gid, grp in old_groups.items():
        if not inserted_regular and grp.get("scope") == "control":
            for new_id, new_grp in regular_new:
                reordered[new_id] = new_grp
            inserted_regular = True
        reordered[gid] = grp
    if not inserted_regular:
        for new_id, new_grp in regular_new:
            reordered[new_id] = new_grp
    for new_id, new_grp in control_new:
        reordered[new_id] = new_grp

    result["groups"] = reordered
    result.setdefault("knowledge", {})["approved"] = False
    return result, parsed_ids


def remove_manual_group(project: Dict[str, Any], group_id: str) -> Dict[str, Any]:
    """删除无 16S 测序记录的手工补录样本组，并同步清理附图中的该组关联。"""
    gid = _validate_group_id(group_id)
    groups = project.get("groups") or {}
    if gid not in groups:
        raise ValueError(f"找不到样本组：{gid}")
    if any(r.get("group") == gid for r in project.get("rows", [])):
        raise ValueError(f"样本组 {gid} 包含 16S 测序记录，不可直接删除；请改为在报告范围中排除")
    grp = groups[gid]
    if not (grp.get("manual_group") or is_no_growth_group(grp)):
        raise ValueError(f"样本组 {gid} 不是手工补录的无菌落样本组，不可删除")

    result = copy.deepcopy(project)
    del result["groups"][gid]
    for photo in result.get("photos") or []:
        if isinstance(photo.get("group_ids"), list):
            photo["group_ids"] = [x for x in photo["group_ids"] if x != gid]
    result.setdefault("knowledge", {})["approved"] = False
    return result


def plan_groups(
    project: Dict[str, Any],
    assignments: Dict[str, str],
    scopes: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """预览样本分组变更、报告范围冲突及会被重置的元数据。"""
    if not isinstance(assignments, dict) or not assignments:
        raise ValueError("请先填写要命名或合并的记录")
    valid_ids = {r["id"] for r in project["rows"]}
    if set(assignments) - valid_ids:
        raise ValueError("存在不属于本项目的序列编号")
    cleaned_assign: Dict[str, str] = {}
    for rec_id, name in assignments.items():
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError("样本编号须为 1 至 80 个有效字符")
        cleaned_assign[rec_id] = name.strip()

    resolved_scopes = scopes or {}
    if not isinstance(resolved_scopes, dict) or any(
        v not in ("include", "exclude", "control") for v in resolved_scopes.values()
    ):
        raise ValueError("无效报告范围")

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for row in project["rows"]:
        target = cleaned_assign.get(row["id"]) or str(row["group"])
        buckets.setdefault(target, []).append(row)
    if set(resolved_scopes) - set(buckets):
        raise ValueError("报告范围指定了不存在的样本组")

    old_members = {
        gid: {r["id"] for r in project["rows"] if r["group"] == gid}
        for gid in project["groups"]
    }
    groups: Dict[str, Dict[str, Any]] = {}
    conflicts: List[Dict[str, Any]] = []
    changes: List[Dict[str, Any]] = []

    for gid, rows in buckets.items():
        origins = list(dict.fromkeys(r["group"] for r in rows))
        originals = [project["groups"][key] for key in origins]
        new_group: Dict[str, Any] = {"id": gid, "confirmed": False}
        for field in GROUP_FIELDS:
            values = list(dict.fromkeys(str(item.get(field, "")) for item in originals))
            new_group[field] = values[0] if len(values) == 1 else _DEFAULT_ON_CONFLICT[field]
            if len(values) > 1 and field not in ("scope", "label", "reason"):
                changes.append({"sample": gid, "field": field, "values": values})

        if not new_group["scope"]:
            if gid in resolved_scopes:
                new_group["scope"] = resolved_scopes[gid]
            else:
                conflicts.append(
                    {
                        "sample": gid,
                        "scopes": list(dict.fromkeys(str(item["scope"]) for item in originals)),
                    }
                )
        elif gid in resolved_scopes and resolved_scopes[gid] != new_group["scope"]:
            raise ValueError("无范围冲突的组不在命名时更改范围，请在分类表中调整")

        # 将普通组重命名/合并为质控/空白/对照名称时，自动切换为质控范围与对应材料类型
        if (
            is_control_name(gid)
            and gid not in resolved_scopes
            and new_group["scope"] == "include"
        ):
            new_group["scope"] = "control"
            if new_group["category"] in ("", "待分类"):
                new_group["category"] = infer_control_category(gid)
            new_group["phase"] = "不适用"
            new_group["phase_source"] = "auto"

        if len({str(item.get("reason", "")) for item in originals}) > 1:
            new_group["reason"] = "；".join(
                f"{item['id']}：{item['reason']}" for item in originals if item.get("reason")
            )
        if gid in old_members and old_members[gid] == {r["id"] for r in rows}:
            new_group["confirmed"] = bool(project["groups"][gid].get("confirmed", False))

        phase_sources = {str(item.get("phase_source", "")) for item in originals}
        unique_phases = {str(item.get("phase", "")) for item in originals}
        new_group["phase_source"] = (
            next(iter(phase_sources)) if len(phase_sources) == 1 and len(unique_phases) == 1 else ""
        )
        new_group["total"] = len(rows)
        groups[gid] = new_group

    # 保留无 16S 测序记录的手工补录样本组（如无菌落生长样本），避免在合并其他组时丢失
    for gid, orig_grp in project.get("groups", {}).items():
        if gid in groups:
            continue
        if _is_manual_empty_group(project, gid, orig_grp):
            preserved = copy.deepcopy(orig_grp)
            preserved["total"] = 0
            groups[gid] = preserved

    changed_records = sum(
        1 for r in project["rows"] if cleaned_assign.get(r["id"], r["group"]) != r["group"]
    )
    return {
        "groups": groups,
        "scope_conflicts": conflicts,
        "metadata_resets": changes,
        "changed_records": changed_records,
    }


def apply_groups(
    project: Dict[str, Any],
    assignments: Dict[str, str],
    scopes: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """应用已规划的分组变更，并对变更成员组重置复核与审校状态。"""
    plan = plan_groups(project, assignments, scopes)
    if not plan["changed_records"]:
        raise ValueError("样本编号未发生变化")
    if plan["scope_conflicts"]:
        raise ValueError("合并包含不同报告范围，请先明确纳入、排除或单列质控")

    result = copy.deepcopy(project)
    old_members = {
        gid: {r["id"] for r in project["rows"] if r["group"] == gid}
        for gid in project["groups"]
    }
    new_members: Dict[str, set[str]] = {gid: set() for gid in plan["groups"]}

    for row in result["rows"]:
        target = str(assignments.get(row["id"]) or row["group"]).strip()
        row.setdefault("source_group", row["group"])
        row["group"] = target
        new_members[target].add(row["id"])

    for row in result["rows"]:
        if old_members.get(row["group"]) != new_members[row["group"]]:
            row["reviewed"] = False

    result["groups"] = {
        gid: {k: v for k, v in g.items() if k != "total"}
        for gid, g in plan["groups"].items()
    }
    result["sample_grouping"] = {"assignments": {r["id"]: r["group"] for r in result["rows"]}}

    # 同步刷新每张附图的 group_ids 与 record_ids，保留无行手工组关联并适配重命名组
    row_to_new_group = {r["id"]: r["group"] for r in result["rows"]}
    for photo in result.get("photos") or []:
        old_gids = photo.get("group_ids")
        if isinstance(old_gids, list):
            next_gids: List[str] = []
            for rid in photo.get("record_ids") or []:
                ng = row_to_new_group.get(rid)
                if ng and ng not in next_gids:
                    next_gids.append(ng)
            for og in old_gids:
                if og in result["groups"] and not new_members.get(og) and og not in next_gids:
                    next_gids.append(og)
            photo["group_ids"] = next_gids
            photo["record_ids"] = [r["id"] for r in result["rows"] if r["group"] in next_gids]

    result.setdefault("knowledge", {})["approved"] = False
    result["qc_ack"] = False
    return result, plan
