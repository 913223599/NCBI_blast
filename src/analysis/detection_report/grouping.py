# -*- coding: utf-8 -*-
"""样本命名、合并规划、范围冲突检测与分组应用。"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

from .constants import infer_control_category, is_control_name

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
    result.setdefault("knowledge", {})["approved"] = False
    result["qc_ack"] = False
    return result, plan
