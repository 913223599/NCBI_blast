# -*- coding: utf-8 -*-
"""鉴定质量自动标记、结果摘要归纳与预览页段落级哈希修订。"""
from __future__ import annotations

import collections
import hashlib
import re
from typing import Any, Dict, List

from . import pathogen_kb as PK
from .constants import FOCUS_TAGS, LOW_TAGS, is_no_hit
from .taxonomy import species_map, species_name


def parse_probabilities(distribution: Any) -> List[float]:
    """从候选概率分布文本中提取百分比数值列表。"""
    return [float(x) for x in re.findall(r"[（(]\s*(\d+(?:\.\d+)?)\s*%\s*[)）]", str(distribution or ""))]


def compute_flags(row: Dict[str, Any]) -> List[str]:
    """根据拉丁名、相似度与候选概率分布生成上游鉴定质量复核标记。"""
    flags: List[str] = []
    no_hit = is_no_hit(row)
    if no_hit:
        combined = f"{row.get('species') or ''} {row.get('latin') or ''}"
        if "测序失败" in combined or re.search(r"sequencing\s*fail", combined, re.I):
            flags.append("测序失败")
        flags.append("未匹配")
        return flags

    ident = row.get("identity")
    if isinstance(ident, (int, float)) and ident < 98.65:
        flags.append("相似度待复核")

    probs = parse_probabilities(row.get("distribution"))
    if not probs:
        flags.append("无候选评分")
    else:
        if probs[0] < 90:
            flags.append("候选种不确定")
        if len(probs) >= 2 and (probs[0] - probs[1]) < 10:
            flags.append("候选评分接近")

    latin = str(row.get("latin") or "")
    if latin.split()[:1] and latin.split()[0].casefold() == "aeromonas":
        flags.append("气单胞菌近缘种")
    return flags


def material_kind(value: Any) -> str:
    text = str(value or "")
    if re.search(r"水|环境|water", text, re.I):
        return "environment"
    if re.search(r"组织|肝|肾|脾|鳃|血|病料|鱼|虾|鸡|鸭|鹅|猪|牛|羊|蛙|鳖|龟|鸽|鹌鹑", text):
        return "animal"
    return "unknown"


def summary_value(project: Dict[str, Any], field: str, default: str) -> str:
    manual = project.get("summary_manual") or {}
    val = manual.get(field)
    return str(val) if val else default


def build_result_summary(project: Dict[str, Any]) -> Dict[str, Any]:
    """按宿主证据与样本材料归纳报告开头的结果摘要。"""
    rows = [
        r
        for r in project["rows"]
        if project["groups"][r["group"]]["scope"] == "include" and r.get("included", True)
    ]
    grouped: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for row in rows:
        if not is_no_hit(row):
            grouped[PK.norm(row["latin"])].append(row)

    sp_map = species_map(project)
    focus: List[Dict[str, Any]] = []
    for latin_key, records in grouped.items():
        filtered = [x for x in records if not (x.get("reviewed") and x.get("tag") in LOW_TAGS)]
        if not filtered:
            continue
        priority = any(x.get("tag") == "重点关注" for x in filtered)
        if priority:
            filtered = [x for x in filtered if x.get("tag") == "重点关注"]
        first = filtered[0]
        adv = PK.advice(project, first)
        manual = priority or any(
            x.get("tag") in FOCUS_TAGS
            and (
                x.get("tag_source") == "历史记忆"
                or (x.get("reviewed") and x.get("tag_source") in ("人工标注", "标注表"))
            )
            for x in filtered
        )
        related = adv["kind"] in ("pathogen", "opportunist", "strain_dependent")
        if not (related or manual):
            continue

        gids = list(dict.fromkeys(x["group"] for x in filtered))
        materials = list(dict.fromkeys(project["groups"][g]["category"] for g in gids))
        kinds = {material_kind(m) for m in materials}
        water_only = kinds == {"environment"}
        samples = "、".join(gids[:3]) + (f"等{len(gids)}组" if len(gids) > 3 else "")
        scope_text = (
            "所填宿主的研究资料"
            if adv["match_level"] == "host"
            else "同组或其他宿主资料，适用性待核实"
            if related
            else "人工标注，适用资料不足"
        )
        impact = adv.get("impact", "") if (related or adv.get("local_record")) else ""
        if impact and not adv["impact_match"]:
            host_label = project.get("meta", {}).get("species") or "本次送检动物"
            impact = (
                "在"
                + "、".join(adv["impact_hosts"])
                + "中"
                + impact.removeprefix("发生感染时").rstrip("。")
                + f"；对{host_label}的适用性尚未确认。"
            )
        relevance = (
            "水样检出作为环境线索，不能据此确认动物感染。"
            if water_only
            else "动物材料需结合临床核查；水样检出仅作为环境线索，不能据此确认动物感染。"
            if "environment" in kinds and "animal" in kinds
            else "材料性质待确认，暂不判断其与宿主感染的关系。"
            if kinds == {"unknown"}
            else "是否与本批动物异常相关，仍需结合采样部位、临床与独立检测核实。"
        )
        score = (
            (0 if adv["match_level"] == "host" else 3)
            + (2 if water_only else 1 if kinds == {"unknown"} else 0)
            + (0 if related else 6)
        )
        manual_impact = (project.get("summary_manual") or {}).get("impacts", {}).get(latin_key, "")
        if manual_impact:
            impact = str(manual_impact)

        focus.append(
            {
                "latin": latin_key,
                "name": species_name(project, first, mapping=sp_map),
                "samples": samples,
                "material_types": materials,
                "kind": adv["kind"],
                "scope": scope_text,
                "impact": impact,
                "manual_impact": bool(manual_impact),
                "relevance": relevance,
                "source_ids": [s["id"] for s in adv["sources"]],
                "match_level": adv["match_level"],
                "water_only": water_only,
                "manual": manual,
                "priority": priority,
                "score": score,
            }
        )

    focus.sort(key=lambda x: (not x["priority"], x["score"], x["name"]))
    marked = [x for x in focus if x["priority"]]
    focus = marked + [x for x in focus if not x["priority"]][: max(0, 2 - len(marked))]

    no_growth_ids = [
        gid
        for gid, g in project.get("groups", {}).items()
        if g.get("scope") == "include"
        and g.get("culture_result") == "no_growth"
        and not any(r["group"] == gid and r.get("included", True) for r in project.get("rows", []))
    ]
    if focus:
        headline = "；".join(f"{x['name']}（{x['samples']}）" for x in focus)
        if no_growth_ids:
            headline += f"；另 {'、'.join(no_growth_ids)} 平板分离培养未见菌落生长，未进行 16S 测序"
        headline += "。"
        impacts = [f"{x['name']}：{x['impact']}" for x in focus if x["impact"]]
    else:
        if not grouped and no_growth_ids:
            headline = f"{'、'.join(no_growth_ids)} 平板分离培养未见菌落生长，未进行 16S 测序。"
        elif not grouped:
            headline = "未获得匹配结果。"
        elif no_growth_ids:
            headline = f"本次未列出重点关注菌，具体结果见 3.1；另 {'、'.join(no_growth_ids)} 平板分离培养未见菌落生长，未进行 16S 测序。"
        else:
            headline = "本次未列出重点关注菌，具体结果见 3.1。"
        impacts = []

    flagged = [
        r["id"]
        for r in rows
        if any(f in r.get("flags", []) for f in ("相似度待复核", "候选评分接近", "候选种不确定", "未匹配"))
    ]
    controls = [r for r in project["rows"] if project["groups"][r["group"]]["scope"] == "control"]
    control_hits = [r["id"] for r in controls if not is_no_hit(r)]
    actions: List[str] = []
    if focus and all(x["water_only"] for x in focus):
        actions.append("核查水样采样条件与对应动物的健康记录；动物出现异常时，再选择动物样本开展独立检测")
    elif focus:
        actions.append("建议复核上述菌种的鉴定结果，并结合症状和采样部位补充相关检测")
    elif flagged:
        actions.append("复核" + "、".join(flagged[:3]) + ("等记录" if len(flagged) > 3 else "") + "的候选结果")
    else:
        actions.append("结合动物表现判断是否需要补充检测")

    if control_hits:
        actions.append("优先核查质控" + "、".join(control_hits[:2]) + "的匹配记录及同批流程")
    elif not controls:
        actions.append("补充同批质控记录")

    all_kinds = {material_kind(project["groups"][r["group"]]["category"]) for r in rows}
    if not all_kinds and no_growth_ids:
        all_kinds = {material_kind(project["groups"][gid]["category"]) for gid in no_growth_ids}
    interpretation = (
        "水样检出仅作为环境线索，不能据此确认动物感染。"
        if all_kinds == {"environment"}
        else "动物材料需结合症状与独立检测核实；水样检出不能单独确认动物感染。"
        if "animal" in all_kinds and "environment" in all_kinds
        else "材料性质待确认，暂不能判断与宿主感染的关系。"
        if all_kinds == {"unknown"}
        else "是否与本批动物异常相关，仍需结合临床及独立检测核实。"
    )
    if impacts and all_kinds == {"animal"}:
        interpretation = ""
    missing_impacts = [x["name"] for x in focus if not x["impact"]]
    if missing_impacts:
        host_label = project.get("meta", {}).get("species") or "本次送检动物"
        interpretation += f"尚无足够资料说明{'、'.join(missing_impacts)}对{host_label}的具体影响。"

    return {
        "headline": summary_value(project, "headline", headline),
        "focus": focus,
        "impacts": impacts,
        "action": summary_value(project, "action", "；".join(actions) + "。"),
        "interpretation": summary_value(project, "interpretation", interpretation),
        "basis_note": "上述为感染时的可能表现，不表示本批已发病。" if impacts else "",
    }


def validate_edits(project: Dict[str, Any]) -> None:
    """校验行内纯文本段落修订与手动摘要字段合法性。"""
    edits = project.get("report_edits", {})
    if not isinstance(edits, dict) or len(edits) > 500:
        raise ValueError("报告文字修订格式无效")
    for key, value in edits.items():
        if not re.fullmatch(r"[a-f0-9]{24}", str(key)) or not isinstance(value, dict):
            raise ValueError("报告文字修订编号无效")
        for field in ("original", "text"):
            if not isinstance(value.get(field), str) or len(value[field]) > 12000:
                raise ValueError("单段文字不能超过 12000 字")

    manual = project.get("summary_manual", {})
    if not isinstance(manual, dict) or set(manual) - {"headline", "interpretation", "action", "impacts"}:
        raise ValueError("手动摘要格式无效")
    for k, v in manual.items():
        if k == "impacts":
            if (
                not isinstance(v, dict)
                or len(v) > 500
                or any(
                    not isinstance(a, str) or not isinstance(b, str) or len(a) > 500 or len(b) > 3000
                    for a, b in v.items()
                )
            ):
                raise ValueError("手动影响说明格式无效")
        elif not isinstance(v, str) or len(v) > 12000:
            raise ValueError("手动摘要文字过长")


def apply_edits(project: Dict[str, Any], blocks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """为报告内容树中可编辑段落绑定稳定哈希键并套用已有修订。"""
    seen: Dict[str, int] = {}
    edits = project.get("report_edits") or {}
    for b in blocks:
        if b.get("kind") != "p" or b.get("edit_key"):
            continue
        if b.get("role") not in ("body", "info") or b.get("readonly"):
            continue
        base = str(b["text"])
        raw = f"{b['role']}\0{base}"
        idx = seen.get(raw, 0)
        seen[raw] = idx + 1
        key = hashlib.sha256(f"{raw}\0{idx}".encode("utf-8")).hexdigest()[:24]
        b["edit_key"] = f"text:{key}"
        b["edit_original"] = base
        saved = edits.get(key)
        if isinstance(saved, dict) and saved.get("original") == base:
            b["text"] = saved["text"]
            b["edited"] = True
    return blocks
