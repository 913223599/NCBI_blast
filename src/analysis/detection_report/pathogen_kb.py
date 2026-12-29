# -*- coding: utf-8 -*-
"""内置病原文献库（QCHI-PATHOGEN-2.4）加载与动物宿主分级匹配引擎。"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, List, Optional

from . import animal_knowledge as AK
from .constants import HOSTS, NO_HIT_RE, TAGS, is_no_hit, is_sequencing_failed, norm_text, normalize_tag
from .paths import get_resource_dir, get_storage_root

_LIB_CACHE: Optional[Dict[str, Any]] = None
_ENTRIES_CACHE: Dict[str, Dict[str, Any]] = {}
_SOURCES_CACHE: Dict[str, Dict[str, Any]] = {}

CATEGORIES: List[str] = ["淡水水产", "海水水产", "家禽", "家畜", "特种养殖"]

_ASSOCIATION_LABELS: Dict[str, str] = {
    "identification": "仅分类鉴定资料",
    "pathogen": "致病相关报道",
    "opportunist": "条件致病报道",
    "strain_dependent": "菌株或分型依赖的致病报道",
    "environment": "环境分离记录",
    "colonization": "定植或菌群检出研究",
    "challenge_negative": "特定试验未见发病",
    "strain_specific": "特定菌株有益作用研究",
    "unknown": "本库适用资料不足",
}

_LOCAL_LABELS: Dict[str, str] = {
    "pathogen": "致病关联",
    "opportunist": "条件致病关联",
    "strain_dependent": "菌株或分型相关",
    "environment": "环境相关",
    "colonization": "携带或定植",
    "unknown": "关联待核实",
}

_SUGGESTED_TAGS: Dict[str, str] = {
    "identification": "待判断",
    "pathogen": "致病相关",
    "opportunist": "条件致病",
    "strain_dependent": "致病相关",
    "environment": "环境/常驻菌",
    "colonization": "环境/常驻菌",
    "challenge_negative": "暂不关注",
    "strain_specific": "暂不关注",
    "unknown": "待判断",
}


def load_library() -> Dict[str, Any]:
    """延迟加载并缓存内置病原文献库 JSON。"""
    global _LIB_CACHE, _ENTRIES_CACHE, _SOURCES_CACHE, CATEGORIES
    if _LIB_CACHE is None:
        lib_path = get_resource_dir() / "evidence" / "library.json"
        data: Dict[str, Any] = json.loads(lib_path.read_text(encoding="utf-8"))
        _LIB_CACHE = data
        CATEGORIES = list(data.get("categories") or CATEGORIES)
        _ENTRIES_CACHE = {norm_text(e["latin"]): e for e in data.get("entries", [])}
        _SOURCES_CACHE = {s["id"]: s for s in data.get("sources", [])}
        return data
    return _LIB_CACHE


def norm(value: Any) -> str:
    return norm_text(value)


def user_store() -> AK.Store:
    return AK.get_store()


def host_name(project: Dict[str, Any], store: Optional[AK.Store] = None) -> str:
    return str(category(project, store=store)["host"] or str(project.get("meta", {}).get("species") or "").strip())


def version(project: Optional[Dict[str, Any]] = None, store: Optional[AK.Store] = None) -> str:
    lib = load_library()
    base = str(lib["version"])
    if not project:
        return base
    active_store = store or user_store()
    host = host_name(project, store=active_store)
    taxa = {norm_text(r.get("latin")) for r in project.get("rows", [])}
    relevant = sorted(
        (r["id"], r["version"], r["active"])
        for r in active_store.read().get("records", {}).values()
        if norm_text(r.get("host")) == norm_text(host) and norm_text(r.get("latin")) in taxa
    )
    if not relevant:
        return base
    digest = hashlib.sha256(json.dumps(relevant).encode("utf-8")).hexdigest()[:12]
    return f"{base}.local.{digest}"


def category(project: Dict[str, Any], store: Optional[AK.Store] = None) -> Dict[str, Any]:
    """最长别名匹配动物宿主，防止牛蛙误判为牛、甲鱼误判为鱼。"""
    load_library()
    active_store = store or user_store()
    text = norm_text(project.get("meta", {}).get("species"))
    selected = str(project.get("meta", {}).get("animal_category") or "")
    matches = [
        (len(norm_text(alias)), h)
        for h in HOSTS
        for alias in h["aliases"]
        if text and norm_text(alias) in text
    ]
    best = max((length for length, _ in matches), default=0)
    unique = {h["name"]: h for length, h in matches if length == best}
    matched_host: Optional[Dict[str, Any]] = next(iter(unique.values())) if len(unique) == 1 else None

    if matched_host is None and text:
        custom = [
            r
            for r in active_store.read().get("records", {}).values()
            if r.get("active") and norm_text(r.get("host")) == text
        ]
        if custom:
            matched_host = {
                "name": custom[0]["host"],
                "group": "自定义宿主",
                "categories": list(dict.fromkeys(r["category"] for r in custom)),
            }

    auto = ""
    if matched_host:
        cats = matched_host["categories"]
        if len(cats) == 1 or matched_host["group"] in ("鸽", "鹌鹑", "蛙", "龟鳖"):
            auto = cats[0]

    chosen = selected or auto
    conflict = bool(selected and matched_host and selected not in matched_host["categories"])
    message = (
        "养殖类别与检测对象不一致，请核实后更新建议"
        if conflict
        else "请填写具体检测对象并选择养殖类别"
        if not chosen or not matched_host
        else ""
    )
    return {
        "value": chosen,
        "label": chosen or "待选择",
        "source": "手动设置" if selected else "按检测对象识别" if auto else "待选择",
        "host": matched_host["name"] if matched_host else "",
        "host_group": matched_host["group"] if matched_host else "",
        "conflict": conflict,
        "message": message,
    }


def phase_label(group: Dict[str, Any]) -> str:
    value = str(group.get("phase") or "待确认")
    if value == "不适用" and not group.get("phase_source"):
        return "不适用（旧版记录，待核实）"
    return value


def _build_local_context(
    local: Dict[str, Any],
    cat: Dict[str, Any],
) -> tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    sid = "LOCAL-" + local["id"]
    source_obj = {
        "id": sid,
        "title": local.get("source_title") or f"本地人工维护：{local['latin']} / {local['host']}",
        "url": local.get("source_url", ""),
        "year": "",
        "study_type": f"本地人工维护 / {local.get('evidence_type', '经验记录')}",
        "local": True,
    }
    ctx = {
        "category": local["category"],
        "host_groups": [cat["host_group"]],
        "hosts": [cat["host"] or local["host"]],
        "host_only": True,
        "kind": local["kind"],
        "impact": local.get("impact", ""),
        "summary": local.get("note") or "本地人工维护的动物宿主关联。",
        "level": f"本地人工维护 / {local.get('evidence_type', '经验记录')}",
        "limits": local.get("note") or "仅限所填动物宿主，人工资料未由程序核实。",
        "sources": [sid],
    }
    return ctx, {sid: source_obj}


def _filter_compatible_contexts(
    contexts: List[Dict[str, Any]],
    cat: Dict[str, Any],
) -> List[Dict[str, Any]]:
    same = [
        c
        for c in contexts
        if c["category"] == "通用"
        or (
            not cat["conflict"]
            and (
                c["category"] == cat["value"]
                or (
                    cat["host_group"] in ("蛙", "龟鳖")
                    and cat["value"] in ("特种养殖", "淡水水产")
                    and c["category"] in ("特种养殖", "淡水水产")
                    and cat["host"] in c["hosts"]
                )
            )
        )
    ]
    compatible: List[Dict[str, Any]] = []
    poultry_groups = {"鸡", "鸭", "鹅", "火鸡", "鸽", "鹌鹑", "家禽"}
    for c in same:
        if c["category"] == "通用":
            compatible.append(c)
            continue
        if c.get("host_only") and cat["host"] not in c["hosts"]:
            continue
        groups = c["host_groups"]
        if cat["host_group"] and (
            cat["host_group"] in groups
            or ("家禽" in groups and cat["host_group"] in poultry_groups)
        ):
            compatible.append(c)
    return compatible


def advice_current(
    project: Dict[str, Any],
    row: Dict[str, Any],
    store: Optional[AK.Store] = None,
) -> bool:
    saved = row.get("tag_advice")
    if not saved:
        return True
    if not isinstance(saved, dict):
        return False
    meta_snap = {k: project.get("meta", {}).get(k, "") for k in ("species", "animal_category")}
    return saved.get("version") == version(project, store=store) and saved.get("context_meta") == meta_snap


def advice(
    project: Dict[str, Any],
    row: Dict[str, Any],
    store: Optional[AK.Store] = None,
) -> Dict[str, Any]:
    """按 4 级优先级计算单条记录的病原文献关联建议。"""
    load_library()
    active_store = store or user_store()
    latin = norm_text(row.get("latin"))
    group = project["groups"].get(row.get("group"), {})
    cat = category(project, store=active_store)
    entry = _ENTRIES_CACHE.get(latin)
    unmatched = not latin or bool(NO_HIT_RE.search(latin))

    contexts = list(entry["contexts"]) if entry else []
    target_host = cat["host"] or str(project.get("meta", {}).get("species") or "")
    local = active_store.record(latin, target_host)
    local_sources: Dict[str, Dict[str, Any]] = {}
    if local:
        local_ctx, local_sources = _build_local_context(local, cat)
        contexts = [local_ctx, *contexts]
        entry = entry or {"latin": local["latin"], "contexts": []}

    compatible = _filter_compatible_contexts(contexts, cat)
    exact = [c for c in compatible if cat["host"] in c["hosts"]]
    applicable = exact or compatible
    primary = applicable[0] if applicable else None
    kind = primary["kind"] if primary else "unknown"

    association = _ASSOCIATION_LABELS[kind]
    tag = _SUGGESTED_TAGS[kind]
    hosts = list(dict.fromkeys(h for x in applicable for h in x["hosts"]))
    host_context = (
        "资料涉及所填宿主"
        if exact
        else "同组或类别级资料；具体宿主待核实"
        if applicable and kind != "environment"
        else "仅环境分离记录，不提供宿主致病结论"
        if primary
        else cat["message"] or "已收录其他宿主资料，本次不自动套用"
        if entry
        else "未收录该候选种的适用证据"
    )
    if local and primary is contexts[0]:
        association = f"人工维护：{_LOCAL_LABELS.get(kind, '关联待核实')}"
        host_context = f"人工关联所填宿主；依据类型：{local.get('evidence_type', '经验记录')}"

    memory = active_store.memory(latin, target_host) if not cat["conflict"] else None
    historical = (
        {
            "id": memory["id"],
            "host": memory["host"],
            "tag": normalize_tag(memory["tag"]),
            "updated": memory["updated"],
            "project_count": len(memory.get("observations", {})),
        }
        if memory
        else None
    )
    if historical:
        tag = historical["tag"]

    uncertain = bool(
        set(row.get("flags", [])) & {"相似度待复核", "候选种不确定", "候选评分接近", "无候选评分", "气单胞菌近缘种"}
    )
    priority = (
        "优先复核"
        if kind in ("pathogen", "opportunist")
        else "核实菌株或分型"
        if kind == "strain_dependent"
        else "核实资料"
    )
    if kind in ("pathogen", "opportunist", "strain_dependent") and re.search(r"水|water", str(group.get("category", "")), re.I):
        priority = "结合动物样本复核"
    if not primary and entry:
        priority = "先核实宿主适用性"
    if uncertain:
        priority += "；同时复核鉴定"

    findings: List[str] = []
    if any(x["kind"] == "colonization" for x in applicable):
        findings.append("有健康携带或定植研究，检出不等于感染")
    if any(x["kind"] == "challenge_negative" for x in applicable):
        findings.append("有特定条件下未发病的感染试验，不能推广为非致病")
    if kind == "identification":
        host_context = "仅用于学名与鉴定区分，不提供动物致病结论"
        findings.append("不得借用同属或近缘种的宿主致病证据")
    if group.get("scope") == "control":
        priority = "质控核查"
    if is_sequencing_failed(row):
        association = "测序失败"
        tag = "测序失败"
        priority = "核查测序峰图与原始记录"
    elif unmatched:
        association = "未匹配"
        tag = "未匹配"
        priority = "核实原始结果"

    refs = {**_SOURCES_CACHE, **local_sources}
    source_ids = list(dict.fromkeys(k for x in applicable for k in x["sources"]))
    impact_ctx = next(
        (
            x
            for x in applicable
            if x.get("impact")
            and (x["kind"] in ("pathogen", "opportunist", "strain_dependent") or (local and x is contexts[0]))
        ),
        None,
    )
    impact_hosts = impact_ctx.get("impact_hosts", impact_ctx["hosts"]) if impact_ctx else []
    limits = "；".join(dict.fromkeys(x.get("limits", "") for x in applicable if x.get("limits")))

    return {
        "association": association,
        "kind": kind,
        "suggested_tag": tag,
        "priority": priority,
        "host_context": host_context,
        "hosts": hosts,
        "identification_pending": uncertain,
        "evidence_notes": findings,
        "summary": (
            primary["summary"]
            if primary
            else "未获得有效候选学名，不作致病关联判别。"
            if unmatched
            else "未匹配本次类别和宿主的适用证据；不等于无致病性。"
        ),
        "impact": impact_ctx.get("impact", "") if impact_ctx else "",
        "impact_hosts": impact_hosts,
        "impact_match": bool(impact_ctx and cat["host"] in impact_hosts),
        "level": primary["level"] if primary else "未匹配适用资料",
        "sources": [refs[k] for k in source_ids if k in refs],
        "limits": limits,
        "memory": historical,
        "local_record": local["id"] if local and primary is contexts[0] else "",
        "adopted_current": advice_current(project, row, store=active_store),
        "library_version": version(project, store=active_store),
        "matched_latin": entry["latin"] if entry else "",
        "category": cat["label"],
        "match_level": "host" if exact else "identification" if kind == "identification" else "group" if primary else "none",
        "other_contexts": [
            {
                "category": x["category"],
                "hosts": x["hosts"],
                "level": x["level"],
                "sources": [refs[k] for k in x["sources"] if k in refs],
            }
            for x in contexts
            if x not in applicable
        ],
        "boundary": "资料关联不代表本次致病；环境样本检出不能单独确认动物感染。",
    }


def state(project: Dict[str, Any], store: Optional[AK.Store] = None) -> Dict[str, Any]:
    lib = load_library()
    active_store = store or user_store()
    coverage = {
        k: sum(any(c["category"] == k for c in e["contexts"]) for e in lib["entries"])
        for k in CATEGORIES
    }
    return {
        "version": lib["version"],
        "updated": lib["updated"],
        "entry_count": len(lib["entries"]),
        "evidence_count": sum(len(e["contexts"]) for e in lib["entries"]),
        "context_meta": {k: project.get("meta", {}).get(k, "") for k in ("species", "animal_category")},
        "categories": CATEGORIES,
        "coverage": coverage,
        "category": category(project, store=active_store),
        "tags": TAGS,
        "rows": {r["id"]: advice(project, r, store=active_store) for r in project["rows"]},
        "sources": lib["sources"],
    }


def bibliography() -> Dict[str, Any]:
    """返回公开病原文献目录，同时标记本地已迁移的原始核对副本。"""
    lib = load_library()
    local_docs_dir = get_storage_root() / "evidence_docs"
    sources: List[Dict[str, Any]] = []
    for original in lib["sources"]:
        s = dict(original)
        linked = [(e, c) for e in lib["entries"] for c in e["contexts"] if s["id"] in c["sources"]]
        s["taxa"] = sorted({e["latin"] for e, _ in linked})
        s["hosts"] = list(dict.fromkeys(h for _, c in linked for h in c["hosts"]))
        s["categories"] = list(dict.fromkeys(c["category"] for _, c in linked))
        s.setdefault("study_type", " / ".join(dict.fromkeys(c["level"] for _, c in linked)) or "资料汇总")
        s.setdefault("access_label", "公开摘要" if str(s.get("file", "")).endswith(".json") else "公开资料")
        fname = str(s.get("file") or "")
        s["local_doc_available"] = bool(fname and (local_docs_dir / fname).is_file())
        kinds = {c["kind"] for _, c in linked}
        label = str(s["study_type"])
        s["study_group"] = (
            "分类鉴定"
            if "分类鉴定" in label
            else "健康携带与环境检出"
            if kinds and kinds <= {"colonization", "environment"}
            else "病例与流行病学"
            if any(x in label for x in ("病例", "疫情", "回顾", "纵向"))
            else "感染与机制研究"
            if any(x in label for x in ("感染", "毒力", "攻毒"))
            else "菌株干预与饲喂"
            if any(x in label for x in ("饲喂", "有益", "干预"))
            else "清单与综合资料"
        )
        sources.append(s)
    return {
        "version": lib["version"],
        "updated": lib["updated"],
        "entry_count": len(lib["entries"]),
        "context_count": sum(len(e["contexts"]) for e in lib["entries"]),
        "categories": CATEGORIES,
        "study_types": sorted({s["study_group"] for s in sources}),
        "sources": sources,
    }


def context(project: Dict[str, Any], store: Optional[AK.Store] = None) -> List[Dict[str, Any]]:
    seen: set[str] = set()
    result: List[Dict[str, Any]] = []
    for row in project["rows"]:
        latin = row.get("latin")
        if (
            not latin
            or is_no_hit(row)
            or latin in seen
            or project["groups"][row["group"]]["scope"] != "include"
            or not row.get("included", True)
        ):
            continue
        seen.add(latin)
        adv = advice(project, row, store=store)
        result.append(
            {
                "候选种": latin,
                "养殖类别": adv["category"],
                "关联依据": adv["association"],
                "适用性": adv["host_context"],
                "证据类型": adv["level"],
                "宿主": adv["hosts"],
                "摘要": adv["summary"],
                "可能影响": adv.get("impact", ""),
                "限制": adv["limits"],
                "来源": [{"题名": s["title"], "链接": s["url"]} for s in adv["sources"]],
            }
        )
    return result
