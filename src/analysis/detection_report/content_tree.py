# -*- coding: utf-8 -*-
"""Word 与 HTML 共享的报告内容树构建器。"""
from __future__ import annotations

import collections
import re
from typing import Any, Dict, List, Sequence

from . import knowledge_contract as KC
from . import pathogen_kb as PK
from . import photos as PH
from .constants import (
    extract_sequencing_fail_reason,
    format_sequencing_fail_note,
    is_no_hit,
    is_sequencing_failed,
)
from .importer import identity_text
from .taxonomy import catalog, genus_name, species_map, species_name

_KIND_ORDER = {"receipt": 0, "plate": 1, "other": 2}


def report_number(project: Dict[str, Any]) -> str:
    explicit = str(project.get("meta", {}).get("report_number") or "").strip()
    if explicit:
        return explicit
    date_part = re.sub(r"\D", "", str(project.get("created") or "")[:10])
    return f"JC-{date_part}-{project['project_id'][-6:].upper()}"


def _photo_order(project: Dict[str, Any]) -> List[Dict[str, Any]]:
    order = {gid: i for i, gid in enumerate(project["groups"])}
    return sorted(
        PH.report_photos(project),
        key=lambda x: (
            tuple(order[g] for g in PH.sample_ids(project, x)) or (-1,),
            _KIND_ORDER.get(str(x.get("kind")), 2),
        ),
    )


def _pairable(project: Dict[str, Any], a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    del project
    for item in (a, b):
        w_cm, _ = PH.normalize_photo_size_cm(item)
        if w_cm > PH.TWO_COLUMN_MAX_WIDTH_CM or len(str(item.get("caption") or "")) >= 120:
            return False
    return True


def _missing(value: Any) -> str:
    text = str(value or "").strip()
    return text if text else "—"


def _phase_label(group: Dict[str, Any]) -> str:
    parts = [str(group.get("pond") or "").strip()]
    if group.get("phase") in ("处理前", "处理后"):
        parts.append(f"处理状态：{group['phase']}")
    return " · ".join(p for p in parts if p) or "—"


def _public_species_name(project: Dict[str, Any], row: Dict[str, Any], sp_map: Dict[str, str]) -> str:
    """对外报告菌名展示：测序失败统一脱敏为专业表述。"""
    if is_sequencing_failed(row):
        return "未获得有效序列"
    return species_name(project, row, mapping=sp_map)


def _public_tag(row: Dict[str, Any]) -> str:
    if is_sequencing_failed(row):
        return "未获有效序列"
    return str(row.get("tag", "待判断") or "待判断")


def _public_note(row: Dict[str, Any], is_control: bool = False) -> str:
    """对外报告备注：测序失败统一转为客观专业说明，不含内部重测/沟通语。"""
    note = str(row.get("note") or "").strip()
    if is_sequencing_failed(row):
        has_internal_words = any(
            kw in note
            for kw in ("重新送样", "重新反应", "已测序", "重测", "核查原始峰图", "测序失败", "浓度低")
        )
        if not note or row.get("tag_source") == "auto" or has_internal_words:
            raw_hint = f"{note} {extract_sequencing_fail_reason(row)}".strip()
            return format_sequencing_fail_note(raw_hint, is_control=is_control)
        return note
    return note or "—"


def _record_label(project: Dict[str, Any], row: Dict[str, Any], named: bool = False) -> str:
    grp = PH.sample_name(project, row["group"]) if named else str(row["group"])
    orig = str(row.get("original_code") or "").strip()
    rid = str(row.get("id") or "")
    parts = [grp]
    if orig and orig != grp and orig != rid:
        parts.append(f"原编号:{orig}")
    if rid and rid != grp:
        parts.append(rid)
    return "\n".join(parts)


def _append_summary(
    blocks: List[Dict[str, Any]],
    summary: Dict[str, Any],
    editing: bool,
) -> None:
    blocks.append({"kind": "p", "text": "结果摘要", "role": "sub"})
    blocks.append(
        {
            "kind": "p",
            "text": "关注重点：" + summary["headline"],
            "role": "body",
            "edit_key": "summary:headline",
            "edit_value": summary["headline"],
            "edit_prefix": "关注重点：",
        }
    )
    for item in summary["focus"]:
        if item["impact"] or editing:
            prefix = f"可能影响：{item['name']}："
            blocks.append(
                {
                    "kind": "p",
                    "text": prefix + (item["impact"] or "（待手动补充）"),
                    "role": "body",
                    "edit_key": f"summary:impact:{item['latin']}",
                    "edit_value": item["impact"],
                    "edit_prefix": prefix,
                }
            )
    if any(item["impact"] for item in summary["focus"]) and summary["basis_note"]:
        blocks.append({"kind": "p", "text": summary["basis_note"], "role": "info", "readonly": True})
    if summary["interpretation"] or editing:
        blocks.append(
            {
                "kind": "p",
                "text": summary["interpretation"],
                "role": "info",
                "edit_key": "summary:interpretation",
                "edit_value": summary["interpretation"],
            }
        )
    blocks.append(
        {
            "kind": "p",
            "text": "后续建议：" + summary["action"],
            "role": "body",
            "edit_key": "summary:action",
            "edit_value": summary["action"],
            "edit_prefix": "后续建议：",
        }
    )


def _is_no_growth_empty(group: Dict[str, Any], row_count: int) -> bool:
    return group.get("culture_result") == "no_growth" and row_count == 0


def _no_growth_note(group: Dict[str, Any]) -> str:
    return str(group.get("note") or "").strip() or "平板分离培养未见菌落生长，未进行 16S 测序"


def _append_results_section(
    blocks: List[Dict[str, Any]],
    project: Dict[str, Any],
    stats_data: Dict[str, Any],
    rows: List[Dict[str, Any]],
    controls: List[Dict[str, Any]],
    included_groups: List[Dict[str, Any]],
    sp_map: Dict[str, str],
    final: bool,
) -> None:
    def para(text: str, role: str = "body", **extra: Any) -> None:
        blocks.append({"kind": "p", "text": text, "role": role, **extra})

    def table(head: List[str], data: List[List[str]], widths: List[int], nums: Sequence[int] = ()) -> None:
        blocks.append({"kind": "table", "head": head, "rows": data, "widths": widths, "numeric_columns": list(nums)})

    para("三 检测结果与质量控制", "h1")
    para("3.1 各样本结果汇总", "sub")
    sample_data: List[List[str]] = []
    for g in included_groups:
        rr = [r for r in rows if r["group"] == g["id"]]
        desc = (f"{g['category']} / " if g.get("name") else "") + _phase_label(g)
        if _is_no_growth_empty(g, len(rr)):
            sample_data.append([f"{PH.sample_name(project, g['id'])}\n{desc}", "—（未送测）", _no_growth_note(g)])
            continue
        hh = [r for r in rr if not is_no_hit(r)]
        counts = collections.Counter(species_name(project, r, mapping=sp_map) for r in hh)
        summary_text = "；".join(f"{name}（{n}条记录）" for name, n in counts.most_common()) or "未获得匹配结果"
        sample_data.append([f"{PH.sample_name(project, g['id'])}\n{desc}", f"{len(hh)} / {len(rr)}", summary_text])
    table(["样本及材料", "匹配记录 / 纳入记录", "候选鉴定结果"], sample_data, [2500, 1300, 4500], [1])

    para("3.2 总体统计", "sub")
    stat_rows: List[List[str]] = [
        ["原始序列记录", str(stats_data["total"]), "条"],
        ["纳入样本组", str(stats_data["sample_groups"]), "组"],
    ]
    if stats_data.get("no_growth_groups", 0) > 0:
        stat_rows.append(["分离培养未见菌落样本组", str(stats_data["no_growth_groups"]), "组"])
    stat_rows.extend(
        [
            ["纳入序列记录", str(stats_data["included"]), "条"],
            ["有匹配结果", str(stats_data["hits"]), "条"],
            ["未匹配记录", str(stats_data["included"] - stats_data["hits"]), "条"],
            ["质控记录", str(stats_data["controls"]), "条"],
            ["排除记录", str(stats_data["excluded"]), "条"],
            ["候选菌种数（去重）", str(stats_data["species_count"]), "种"],
        ]
    )
    table(
        ["统计指标", "数量", "单位"],
        stat_rows,
        [4900, 1700, 1700],
        [1, 2],
    )
    para("质控和排除记录不计入样本统计。候选菌种数按首位匹配学名去重。", "info")

    if stats_data["hits"]:
        para("候选菌种统计", "sub")
        table(
            ["首位匹配菌种（候选）", "记录数", "占匹配记录比例"],
            [[name, str(n), f"{n / stats_data['hits']:.1%}"] for name, n in stats_data["species"]],
            [4900, 1200, 2200],
            [1, 2],
        )
        para("菌属统计", "sub")
        table(
            ["菌属", "记录数", "占匹配记录比例"],
            [[genus_name(project, g), str(n), f"{n / stats_data['hits']:.1%}"] for g, n in stats_data["genus"]],
            [4900, 1200, 2200],
            [1, 2],
        )
    para("记录比例仅用于描述本次送检记录构成，不代表原样本菌量、相对丰度或感染率。")
    para("3.3 鉴定说明", "sub")
    pending = sum(1 for r in rows if not r.get("reviewed"))
    para("表中菌名为序列比对候选结果。比对明细见附录A，人工标注见附录C。")
    if pending and not final:
        para(f"尚有 {pending} 条纳入记录待人工核对。", "info", readonly=True)

    para("3.4 质量控制", "sub")
    if controls:
        ctrl_rows = [
            [
                _record_label(project, r, True),
                _public_species_name(project, r, sp_map),
                "—" if is_no_hit(r) else identity_text(r["identity"]),
                "未获有效序列" if is_sequencing_failed(r) else "未匹配" if is_no_hit(r) else "有匹配结果",
            ]
            for r in controls
        ]
        table(["质控样本 / 序列编号", "首位匹配菌种（候选）", "相似度", "匹配情况"], ctrl_rows, [2800, 2500, 1200, 1800], [2, 3])
        if stats_data["control_hits"]:
            para("质控存在匹配记录，应核实是否为同批实验空白，并结合试剂、培养基及操作背景复查。该结果不能单独确定污染来源或判定整批失效。")
        elif not any(is_sequencing_failed(r) for r in controls):
            para("本次提供的质控记录均未获得匹配结果。")
        if any(is_sequencing_failed(r) for r in controls):
            para("质控样本未获得有效可读序列，暂不能作为有效阴性对照，建议结合同批质控记录核查。")
    else:
        para("未提供质控记录，暂不能评价本批相关质控表现。")
    if project.get("qc_review"):
        para("质控复核意见：" + str(project["qc_review"]))


def _append_appendices(
    blocks: List[Dict[str, Any]],
    project: Dict[str, Any],
    rows: List[Dict[str, Any]],
    controls: List[Dict[str, Any]],
    sp_map: Dict[str, str],
    show_knowledge: bool,
    valid_knowledge: bool,
    final: bool,
) -> None:
    def para(text: str, role: str = "body", **extra: Any) -> None:
        blocks.append({"kind": "p", "text": text, "role": role, **extra})

    def table(head: List[str], data: List[List[str]], widths: List[int], nums: Sequence[int] = ()) -> None:
        blocks.append({"kind": "table", "head": head, "rows": data, "widths": widths, "numeric_columns": list(nums)})

    para("附录A 比对结果明细", "h1break")
    para("菌名采用当前核对名称；候选分布、E值和访问号保留原文件内容，相似度统一以百分数显示；未提供的值以“—”表示。")
    for label, records in (("样本记录", rows), ("质控记录", controls)):
        if not records:
            continue
        para(label, "sub")
        data = [
            [
                _record_label(project, r),
                _public_species_name(project, r, sp_map),
                "—" if is_sequencing_failed(r) else str(r.get("distribution") or ""),
                identity_text(r.get("identity")),
                _missing(r.get("evalue")),
                _missing(r.get("accession")),
            ]
            for r in records
        ]
        table(["样本 / 序列编号", "首位匹配", "原始候选分布", "相似度", "E值", "访问号"], data, [1650, 1450, 2350, 1000, 800, 1050], [3, 4, 5])

    used_latins = {r["latin"] for r in rows + controls}
    report_names = [x for x in catalog(project) if x["latin"] in used_latins]
    para("附录B 拉丁文对照", "h1")
    if report_names:
        table(["中文名", "拉丁文"], [[x["display"], x["latin"]] for x in report_names], [3500, 4800])
    else:
        para("未获得匹配结果，无拉丁文对照。")

    para("附录C 人工标注记录", "h1")
    no_growth_included = [
        g["id"]
        for g in project.get("groups", {}).values()
        if g.get("scope") == "include"
        and _is_no_growth_empty(g, sum(1 for r in rows if r["group"] == g["id"]))
    ]
    if rows:
        if final:
            table(
                ["样本 / 序列编号", "菌名", "关注标注", "人工备注"],
                [[_record_label(project, r), _public_species_name(project, r, sp_map), _public_tag(r), _public_note(r)] for r in rows],
                [1900, 2300, 1900, 2200],
            )
        else:
            table(
                ["样本 / 序列编号", "菌名", "复核状态", "关注标注", "人工备注"],
                [
                    [
                        _record_label(project, r),
                        _public_species_name(project, r, sp_map),
                        "已复核" if r.get("reviewed") else "待复核",
                        _public_tag(r),
                        _public_note(r),
                    ]
                    for r in rows
                ],
                [1700, 2000, 1100, 1700, 1800],
                [2],
            )
    else:
        para("本次纳入样本均未进行 16S 测序，无序列标注明细。")
    if no_growth_included:
        para(
            f"另含 {len(no_growth_included)} 个分离培养未见菌落生长样本组（{'、'.join(no_growth_included)}），未进行 16S 测序，详见表 3.1 及样本附图。",
            "info",
        )
    para("标注为人工关注意见，不改变统计范围。“未见致病证据”不代表排除致病性；非致病性结论仅限已核实菌株。")

    k = project.get("knowledge", {})
    references: List[Dict[str, Any]] = []
    source_numbers: Dict[str, int] = {}

    def ref_url(ref: Dict[str, Any]) -> str:
        val = ref.get("url", "")
        return val.strip() if isinstance(val, str) else ""

    def register_ref(ref: Dict[str, Any]) -> int | None:
        url = ref_url(ref)
        if not url:
            return None
        key = url.rstrip("/")
        if key not in source_numbers:
            references.append(ref)
            source_numbers[key] = len(references)
        return source_numbers[key]

    cited = KC.reference_mode(k) != "none"
    if cited and show_knowledge:
        for ref in k.get("references", []):
            references.append(ref)
            url = ref_url(ref)
            if url:
                source_numbers.setdefault(url.rstrip("/"), len(references))

    adopted = [r for r in rows if r.get("tag_advice")]
    if adopted:
        para("标注依据", "sub")
        seen: set[tuple[Any, Any]] = set()
        advice_rows: List[List[str]] = []
        for r in adopted:
            a = r["tag_advice"]
            pair = (r["latin"], a.get("version"))
            if pair in seen:
                continue
            seen.add(pair)
            nums = list(dict.fromkeys(register_ref(ref) for ref in a.get("sources", []))) if cited else []
            basis = str(a.get("association") or "已采用的关联资料")
            if not PK.advice_current(project, r):
                basis += "；适用资料待重新核对"
            basis += "".join(f"[{n}]" for n in nums if n)
            advice_rows.append([species_name(project, r, mapping=sp_map), basis])
        table(["菌名", "关联依据"], advice_rows, [2700, 5600])

    if references:
        para("附录D 参考资料", "h1")
        if show_knowledge and not valid_knowledge:
            para("解读草稿所列来源尚待人工核对。", "info", readonly=True)
        for idx, ref in enumerate(references, 1):
            title = str(ref.get("title") or "").strip() or "题名待核对"
            para(f"[{idx}] {title}\n{ref_url(ref) or '来源链接待核对'}", "reference")
            if idx < len(references):
                blocks[-1]["keep_next"] = True


def build(
    project: Dict[str, Any],
    final: bool,
    stats_data: Dict[str, Any],
    editing: bool = False,
) -> List[Dict[str, Any]]:
    """生成 Word 与 HTML 共用的结构化报告内容树。"""
    meta = project["meta"]
    rows = [
        r
        for r in project["rows"]
        if project["groups"][r["group"]]["scope"] == "include" and r.get("included", True)
    ]
    controls = [r for r in project["rows"] if project["groups"][r["group"]]["scope"] == "control"]
    visible_groups = [g for g in stats_data["groups"] if g["scope"] != "exclude"]
    included_groups = [g for g in visible_groups if g["scope"] == "include"]
    pictures = _photo_order(project)
    sp_map = species_map(project)
    blocks: List[Dict[str, Any]] = []

    def para(text: str, role: str = "body", **extra: Any) -> None:
        blocks.append({"kind": "p", "text": text, "role": role, **extra})

    state_text = "审核确认稿" if final else "预览稿 待审核签发"
    para(str(meta["title"]), "title")
    para(f"报告编号：{report_number(project)}    报告日期：{_missing(meta.get('report_date'))}", "meta")
    para(f"报告状态：{state_text}", "meta")
    para(f"送检对象：{_missing(meta.get('species'))}    委托方：{_missing(meta.get('client'))}", "info")
    para(f"采样日期：{_missing(meta.get('collection_date'))}    收样日期：{_missing(meta.get('received_date'))}", "info")

    _append_summary(blocks, stats_data["result_summary"], editing=editing)
    ng_count = int(stats_data.get("no_growth_groups") or 0)
    ng_suffix = f"（含{ng_count}个分离培养未见菌落样本组）" if ng_count > 0 else ""
    para(
        f"检测范围：{stats_data['sample_groups']}个样本组{ng_suffix}、{stats_data['included']}条纳入记录，"
        f"其中匹配{stats_data['hits']}条、未匹配{stats_data['included'] - stats_data['hits']}条；"
        f"另有质控{stats_data['controls']}条、排除{stats_data['excluded']}条。",
        "info",
        readonly=True,
    )

    para("一 样本信息与检测范围", "h1")
    group_table_rows: List[List[str]] = []
    for g in visible_groups:
        row_cnt = g["count"] if g["scope"] == "include" else g["total"]
        if _is_no_growth_empty(g, row_cnt):
            rec_count_text = "0（未送测）" if g["scope"] == "include" else "0"
            rec_type_text = "样本（未见菌落）" if g["scope"] == "include" else "质控（未见菌落）"
        else:
            rec_count_text = str(row_cnt)
            rec_type_text = "样本" if g["scope"] == "include" else "质控"
        group_table_rows.append(
            [
                PH.sample_name(project, g["id"]),
                g["category"],
                _phase_label(g),
                rec_count_text,
                rec_type_text,
            ]
        )
    blocks.append(
        {
            "kind": "table",
            "head": ["样本编号及名称", "材料类型", "采样点及处理状态", "记录数", "记录类型"],
            "rows": group_table_rows,
            "widths": [2100, 1200, 3000, 900, 1100],
            "numeric_columns": [3, 4],
        }
    )
    para("统计单位为序列记录和样本组，不代表动物个体数或生物学重复数。")
    logistics = "；".join(
        f"{label}：{str(meta.get(key) or '').strip()}"
        for label, key in (("物流信息", "logistics"), ("收样状态", "received"))
        if str(meta.get(key) or "").strip()
    )
    if logistics:
        para(logistics + "。", "info")
    if project.get("csv_import", {}).get("generated_ids"):
        para("记录号按原文件行序编制，样本归属见样本信息表。")

    excluded = [g for g in stats_data["groups"] if g["scope"] == "exclude"]
    single_excluded = [r for r in project["rows"] if project["groups"][r["group"]]["scope"] == "include" and not r.get("included", True)]
    if excluded or single_excluded:
        parts = [f"{g['id']}（{g['total']}条）：{g.get('reason') or '人工排除'}" for g in excluded]
        parts.extend(
            f"{r['id']}：{'未获得有效可读序列' if is_sequencing_failed(r) else (r.get('exclude_reason') or '单条人工排除')}"
            for r in single_excluded
        )
        para("排除范围：" + "；".join(parts) + "。")

    para("二 检测方法" + ("与样本附图" if pictures else ""), "h1")
    para("检测方法：" + _missing(meta.get("method")).rstrip("。") + "。", keep_next=True)
    para("比对数据库：" + _missing(meta.get("database")).rstrip("。") + "。")

    idx = 0
    while idx < len(pictures):
        photo = pictures[idx]
        pair = idx + 1 < len(pictures) and _pairable(project, photo, pictures[idx + 1])
        blocks.append({"kind": "figure", "photo": photo, "caption": PH.caption_text(project, photo, idx + 1), "number": idx + 1, "pair_next": pair})
        if pair:
            idx += 1
            nxt = pictures[idx]
            blocks.append({"kind": "figure", "photo": nxt, "caption": PH.caption_text(project, nxt, idx + 1), "number": idx + 1})
        idx += 1

    _append_results_section(blocks, project, stats_data, rows, controls, included_groups, sp_map, final)

    k = project.get("knowledge", {})
    valid_knowledge = bool(k.get("approved") and stats_data["knowledge_current"] and KC.sources_reviewed(k))
    show_knowledge = valid_knowledge or (not final and any(str(k.get(key, "")).strip() for key in KC.section_keys()))
    if show_knowledge:
        para("四 结果解读与后续建议", "h1")
        if not valid_knowledge:
            para("以下解读尚未审核，仅供预览。", "info", readonly=True)
        tmpl, _, _ = KC.load_template()
        for section in tmpl["sections"]:
            texts = KC.paragraphs(k.get(section["key"], ""))
            visible = [(i, t) for i, t in enumerate(texts) if t.partition("：")[2].strip() or "：" not in t]
            if not visible:
                continue
            para(str(section["title"]), "sub")
            for p_idx, text in visible:
                display = KC.report_paragraph(text)
                if KC.reference_mode(k) == "none":
                    display = KC.remove_citations(display)
                para(display, edit_key=f"knowledge:{section['key']}:{p_idx}", edit_value=display)

    sec_label = "五" if show_knowledge else "四"
    para(f"{sec_label} 声明与审核信息", "h1")
    para("本报告为送检序列的比对及人工分类结果，不能单独用于疾病确诊或处理效果评价。", keep_next=True)
    para(f"审核人：{meta.get('reviewer') or '待填写'}    报告状态：{state_text}", "end", readonly=True)

    _append_appendices(blocks, project, rows, controls, sp_map, show_knowledge, valid_knowledge, final)
    return blocks
