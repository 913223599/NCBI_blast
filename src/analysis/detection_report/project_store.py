# -*- coding: utf-8 -*-
"""检测报告项目持久化仓库：按 project_id 细粒度加锁、统计、11 项发布门禁与导出。"""
from __future__ import annotations

import collections
import copy
import csv
import datetime as dt
import hashlib
import io
import json
import logging
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import ai_bridge as AB
from . import flags_and_summary as FS
from . import importer as IMP
from . import knowledge_contract as KC
from . import pathogen_kb as PK
from . import photos as PH
from .constants import (
    SCHEMA_VERSION,
    extract_sequencing_fail_reason,
    format_sequencing_fail_note,
    has_chinese,
    infer_control_category,
    is_control_name,
    is_no_hit,
    is_sequencing_failed,
    normalize_tag,
    now_iso,
    prefill_no_hit_row,
)
from .paths import atomic_write_text, get_resource_dir, get_storage_root, load_report_config
from .taxonomy import catalog, genus_name

logger = logging.getLogger(__name__)


def included_rows(project: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        r
        for r in project["rows"]
        if project["groups"][r["group"]]["scope"] == "include" and r.get("included", True)
    ]


def fingerprint(project: Dict[str, Any]) -> str:
    """计算项目内容指纹，任何关键变更都会令既有知识审校失效。"""
    payload: Dict[str, Any] = {
        "source": project.get("source_sha256", ""),
        "groups": project["groups"],
        "rows": [{k: r.get(k) for k in ("id", "included", "tag", "note")} for r in project["rows"]],
        "meta": project["meta"],
        "pathogen_library": PK.version(project),
    }
    if KC.reference_mode(project.get("knowledge", {})) == "none":
        payload["knowledge_reference_mode"] = "none"
    advised = {r["id"]: r["tag_advice"] for r in project["rows"] if r.get("tag_advice")}
    if advised:
        payload["tag_advice"] = advised
    for key in ("taxon_names", "genus_names", "sample_grouping", "report_edits", "summary_manual"):
        if project.get(key):
            payload[key] = project[key]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compute_stats(
    project: Dict[str, Any],
    bridge: Optional[AB.ReplyBridge] = None,
) -> Dict[str, Any]:
    rows = included_rows(project)
    hits = [r for r in rows if not is_no_hit(r)]
    species_cnt = collections.Counter(r["latin"] for r in hits)
    names = catalog(project)
    display_map = {x["latin"]: x["display"] for x in names}
    genus_cnt = collections.Counter(r["latin"].split()[0] for r in hits if r.get("latin"))
    groups_summary: List[Dict[str, Any]] = []
    for gid, g in project["groups"].items():
        gr = [r for r in project["rows"] if r["group"] == gid]
        active = [r for r in rows if r["group"] == gid]
        groups_summary.append(
            {
                **g,
                "total": len(gr),
                "count": len(active),
                "species": len({r["latin"] for r in active if not is_no_hit(r)}),
            }
        )
    controls = [r for r in project["rows"] if project["groups"][r["group"]]["scope"] == "control"]
    warnings: List[str] = []
    if any(not g.get("confirmed") for g in project["groups"].values()):
        warnings.append("样本分组尚未全部确认")
    if any(g["scope"] == "include" and g["category"] == "待分类" for g in project["groups"].values()):
        warnings.append("报告范围中仍有待分类样本")
    if any(not is_no_hit(r) for r in controls):
        warnings.append("空白对照有匹配记录，需质控复核")
    if any("测序失败" in r.get("flags", []) for r in controls):
        warnings.append("质控有测序失败记录，不能作为有效阴性结果，需质控复核")
    if any(r.get("flags") and not r.get("reviewed") for r in hits):
        warnings.append("存在候选种或近缘种鉴定待复核记录")

    reviewed = sum(1 for r in rows if r.get("reviewed"))
    if reviewed < len(rows):
        warnings.append(f"还有 {len(rows) - reviewed} 条报告记录未完成标注复核")

    k = project.get("knowledge", {})
    latest_ok = bridge.knowledge_latest(project) if bridge is not None else True
    current = (
        k.get("basis") == fingerprint(project)
        and KC.sources_reviewed(k)
        and not KC.check_knowledge(k)
        and latest_ok
    )
    if not k.get("approved") or not current:
        warnings.append("知识段落未审校或已随数据变更失效")

    excluded_count = sum(
        1
        for r in project["rows"]
        if project["groups"][r["group"]]["scope"] == "exclude"
        or (project["groups"][r["group"]]["scope"] == "include" and not r.get("included", True))
    )
    no_growth_group_ids = [
        g["id"]
        for g in groups_summary
        if g["scope"] == "include" and g.get("culture_result") == "no_growth" and g["count"] == 0
    ]
    sample_group_ids = {r["group"] for r in rows} | set(no_growth_group_ids)
    return {
        "total": len(project["rows"]),
        "included": len(rows),
        "hits": len(hits),
        "excluded": excluded_count,
        "controls": len(controls),
        "control_hits": sum(1 for r in controls if not is_no_hit(r)),
        "sample_groups": len(sample_group_ids),
        "no_growth_groups": len(no_growth_group_ids),
        "species": [(display_map.get(g, g), n) for g, n in species_cnt.most_common()],
        "name_catalog": names,
        "genus_names": {g: genus_name(project, g) for g in genus_cnt},
        "genus": genus_cnt.most_common(),
        "species_count": len(species_cnt),
        "groups": groups_summary,
        "reviewed": reviewed,
        "review_flags": sum(1 for r in hits if r.get("flags")),
        "pending_review": len(rows) - reviewed,
        "uncertain": sum(
            1
            for r in hits
            if not r.get("reviewed")
            and any(f in r.get("flags", []) for f in ("候选种不确定", "相似度待复核", "无候选评分"))
        ),
        "identity_min": min((r["identity"] for r in hits if isinstance(r.get("identity"), (int, float))), default=None),
        "identity_max": max((r["identity"] for r in hits if isinstance(r.get("identity"), (int, float))), default=None),
        "warnings": warnings,
        "knowledge_current": current,
        "pathogen": PK.state(project),
        "result_summary": FS.build_result_summary(project),
    }


def release_errors(
    project: Dict[str, Any],
    bridge: Optional[AB.ReplyBridge] = None,
) -> List[str]:
    """审核确认稿 11 项硬发布门禁检查。"""
    s = compute_stats(project, bridge=bridge)
    errors: List[str] = []
    inc = included_rows(project)
    if any(not PK.advice_current(project, r) for r in inc):
        errors.append("已采用的菌种资料适用性已变化，请重新匹配并复核")
    if not s["included"] and not s["sample_groups"]:
        errors.append("没有纳入报告的数据")
    if any(not g.get("confirmed") or g["category"] == "待分类" for g in project["groups"].values()):
        errors.append("请先确认全部样本分组")
    if s["reviewed"] < s["included"]:
        errors.append("请复核报告范围内的所有记录")
    k = project.get("knowledge", {})
    if not k.get("approved") or not s["knowledge_current"]:
        errors.append("请审校并确认当前数据对应的知识段落")
    if bridge is not None and not bridge.knowledge_latest(project):
        errors.append("知识初稿已有更新，请采用最新回复后重新审校")
    if KC.check_knowledge(k, include_references=False):
        errors.append("请按九主题格式整理正文；不适用主题可留空，每节至少一段")
    if not KC.sources_reviewed(k):
        errors.append("请逐条核对参考资料出处及其对正文论述的支持")
    if not str(project.get("meta", {}).get("reviewer") or "").strip():
        errors.append("请填写审核人")
    ctrl_failed = any(
        project["groups"][r["group"]]["scope"] == "control" and "测序失败" in r.get("flags", [])
        for r in project["rows"]
    )
    if (s["control_hits"] or ctrl_failed) and (
        not project.get("qc_ack") or not str(project.get("qc_review") or "").strip()
    ):
        errors.append("空白对照异常或测序失败须填写复核意见并确认")
    allowed = {r["latin"] for r in inc}
    if any(x["pending"] for x in s["name_catalog"] if x["latin"] in allowed):
        errors.append("请核对尚未收录的中文菌名")
    if any(
        "中文名待补充" in genus_name(project, g) or genus_name(project, g).startswith("待核实")
        for g, _ in s["genus"]
    ):
        errors.append("请核对尚未收录的中文菌属名")
    return errors


def build_ai_prompt(project: Dict[str, Any]) -> str:
    """组装发送给 LLM / 网页助手的完整提示词（严禁包含任何图片数据）。"""
    rows = included_rows(project)
    s = compute_stats(project)
    used_latins = {r["latin"] for r in rows}
    no_growth_samples = [
        {
            "样本编号": g["id"],
            "样本名称": project["groups"][g["id"]].get("name", ""),
            "材料类型": g["category"],
            "采样点": g["pond"],
            "处理状态": g["phase"],
            "说明": str(g.get("note") or "平板分离培养未见菌落生长，未进行 16S 测序"),
        }
        for g in s["groups"]
        if g["scope"] == "include" and g.get("culture_result") == "no_growth" and g["count"] == 0
    ]
    ctx: Dict[str, Any] = {
        "检测对象": project["meta"].get("species", ""),
        "样本分组": [
            {
                **{k: g[k] for k in ("id", "category", "pond", "phase", "scope")},
                **(
                    {"culture_result": "no_growth", "note": g.get("note", "")}
                    if g.get("culture_result") == "no_growth"
                    else {}
                ),
            }
            for g in project["groups"].values()
            if g["scope"] != "exclude"
        ],
        "纳入序列记录数": s["included"],
        "中文名称对照": {x["latin"]: x["display"] for x in s["name_catalog"] if x["latin"] in used_latins},
        "首位匹配候选种": sorted({r["latin"] for r in rows if not is_no_hit(r)}),
        "待复核示例": [
            {"编号": r["id"], "候选分布": r["distribution"], "相似度": r["identity"]}
            for r in rows
            if any(flag in r.get("flags", []) for flag in ("候选种不确定", "相似度待复核"))
        ],
        "质控": [
            {
                "编号": r["id"],
                "首位匹配": "未获得有效可读序列" if is_sequencing_failed(r) else r["latin"],
                "相似度": r["identity"],
            }
            for r in project["rows"]
            if project["groups"][r["group"]]["scope"] == "control"
        ],
        "样本匹配汇总": [
            {
                "样本编号": g["id"],
                "样本名称": project["groups"][g["id"]].get("name", ""),
                "材料类型": g["category"],
                "采样点": g["pond"],
                "处理状态": g["phase"],
                "纳入记录数": g["count"],
                "候选种名数": g["species"],
                "培养结果": (
                    "未见菌落生长（未进行16S测序）"
                    if g.get("culture_result") == "no_growth" and g["count"] == 0
                    else "已分离并送检16S测序"
                ),
                **(
                    {"说明": str(g.get("note") or "平板分离培养未见菌落生长，未进行 16S 测序")}
                    if g.get("culture_result") == "no_growth" and g["count"] == 0
                    else {}
                ),
            }
            for g in s["groups"]
            if g["scope"] == "include"
        ],
        "质控复核意见": project.get("qc_review", ""),
        "采样日期": project["meta"].get("collection_date", ""),
        "收样日期": project["meta"].get("received_date", ""),
        "养殖类别与宿主匹配": PK.category(project),
        "菌种关联资料": PK.context(project),
        "重点线索": s["result_summary"],
        "解释边界": "资料关联与本次致病分开；未收录、环境来源或有益菌株研究均不能证明本次非致病。不得根据处理状态判定致病性。",
    }
    if no_growth_samples:
        ctx["未见菌落生长样本"] = no_growth_samples
    logistics_text = str(project["meta"].get("logistics") or "").strip()
    received_text = str(project["meta"].get("received") or "").strip()
    if logistics_text:
        ctx["物流信息"] = logistics_text
    if received_text:
        ctx["收样状态"] = received_text
    return KC.build_prompt(ctx, mode=KC.reference_mode(project.get("knowledge", {})))


def export_annotations_csv(project: Dict[str, Any]) -> bytes:
    """导出带公式注入防护（= + - @ 前缀转义）的 UTF-8-BOM 标注 CSV。"""
    sio = io.StringIO()
    writer = csv.writer(sio)
    writer.writerow(
        [
            "序列编号",
            "原始编号",
            "命名后样本编号",
            "原始分组",
            "材料类型",
            "塘口",
            "处理状态",
            "范围",
            "首位匹配",
            "相似度",
            "标注",
            "已复核",
            "备注",
            "排除理由",
            "关联依据",
            "建议关注",
            "资料版本",
            "资料链接",
        ]
    )
    for r in project["rows"]:
        g = project["groups"][r["group"]]
        adv = PK.advice(project, r)
        values = [
            r["id"],
            r.get("original_code", ""),
            r["group"],
            r.get("source_group", r["group"]),
            g["category"],
            g.get("pond", ""),
            PK.phase_label(g),
            g["scope"],
            r.get("species", ""),
            IMP.identity_text(r.get("identity")),
            r.get("tag", "待判断"),
            r.get("reviewed", False),
            r.get("note", ""),
            r.get("exclude_reason") or g.get("reason", ""),
            adv["association"],
            adv["priority"],
            adv["library_version"],
            "；".join(src["url"] for src in adv["sources"] if src.get("url")),
        ]
        safe_values = [
            f"'{v}" if str(v).startswith(("=", "+", "-", "@")) else v
            for v in values
        ]
        writer.writerow(safe_values)
    return ("\ufeff" + sio.getvalue()).encode("utf-8")


def validate_project(project: Dict[str, Any], storage_root: Optional[Path] = None) -> Dict[str, Any]:
    if not isinstance(project, dict):
        raise ValueError("项目格式不正确")
    meta = project.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("缺少项目元信息")
    if meta.get("animal_category", "") not in ["", *PK.CATEGORIES]:
        raise ValueError("无效养殖类别")
    if project.get("schema") != SCHEMA_VERSION or not re.fullmatch(r"[a-f0-9]{32}", str(project.get("project_id") or "")):
        raise ValueError("项目格式不正确")
    if (
        not isinstance(project.get("rows"), list)
        or not isinstance(project.get("groups"), dict)
        or (not project["rows"] and not project["groups"])
    ):
        raise ValueError("项目没有有效数据")
    for date_key in ("collection_date", "received_date", "report_date"):
        val = meta.get(date_key, "")
        if val:
            try:
                dt.date.fromisoformat(str(val))
            except ValueError as exc:
                raise ValueError("采样日期、收样日期及报告日期请使用有效的年-月-日") from exc
    for field_key, label in (("logistics", "物流信息"), ("received", "样本状态")):
        raw_val = meta.get(field_key, "")
        if raw_val is None:
            meta[field_key] = ""
        elif not isinstance(raw_val, str) or len(raw_val) > 500:
            raise ValueError(f"{label}需为不超过 500 字符的文本")

    seen: set[str] = set()
    for r in project["rows"]:
        if r["id"] in seen or r["group"] not in project["groups"]:
            raise ValueError("项目存在重复编号或无效分组")
        seen.add(r["id"])
        r["identity"] = IMP.identity_value(r.get("identity"), allow_missing=is_no_hit(r))
        r["tag"] = normalize_tag(r.get("tag"))
        r["flags"] = FS.compute_flags(r)

    valid_taxa = {r["latin"] for r in project["rows"]}
    valid_genera = {x.split()[0] for x in valid_taxa if x}
    for key, allowed in (("taxon_names", valid_taxa), ("genus_names", valid_genera)):
        values = project.get(key, {})
        if not isinstance(values, dict) or any(
            k not in allowed or not isinstance(v, str) or len(v) > 100 or (v and not has_chinese(v))
            for k, v in values.items()
        ):
            raise ValueError("请为当前候选菌填写有效的中文显示名")

    PH.validate_photos(project, storage_root=storage_root)
    FS.validate_edits(project)
    return project


def _heal_meta(meta: Dict[str, Any]) -> bool:
    changed = False
    cfg = load_report_config()
    method_val = str(meta.get("method") or "")
    if not method_val.strip() or "上游实验流程待核实" in method_val:
        new_method = str(cfg.get("default_method") or "").strip()
        if new_method and new_method != method_val:
            meta["method"] = new_method
            changed = True
    db_val = str(meta.get("database") or "")
    if not db_val.strip() or "数据库版本待核实" in db_val:
        new_db = str(cfg.get("default_database") or "").strip()
        if new_db and new_db != db_val:
            meta["database"] = new_db
            changed = True
    for optional_key in ("logistics", "received", "report_date"):
        if optional_key not in meta:
            meta[optional_key] = ""
            changed = True
    return changed


def _heal_groups(groups: Dict[str, Any], rows: Optional[List[Any]]) -> bool:
    changed = False
    for gid, g in groups.items():
        if not isinstance(g, dict) or g.get("confirmed"):
            continue
        if (
            is_control_name(gid)
            and g.get("scope") == "include"
            and str(g.get("category") or "") in ("", "待分类")
        ):
            g["scope"] = "control"
            g["category"] = infer_control_category(gid)
            g["phase"] = "不适用"
            g["phase_source"] = "auto"
            changed = True
        # 恢复上一版误自动排除且未人工确认的测序失败分组（如实写入报告，改用专业文案）
        elif (
            g.get("scope") == "exclude"
            and g.get("category") == "未获有效序列"
            and g.get("reason") == "未获得有效可读序列"
        ):
            g["scope"] = "include"
            g["category"] = "待分类"
            g["phase"] = "待确认"
            g["phase_source"] = ""
            g["reason"] = ""
            changed = True
            if isinstance(rows, list):
                for r in rows:
                    if (
                        isinstance(r, dict)
                        and r.get("group") == gid
                        and not r.get("reviewed")
                        and not r.get("included", True)
                        and r.get("exclude_reason") == "未获得有效可读序列"
                    ):
                        r["included"] = True
                        r["exclude_reason"] = ""
                        changed = True
    return changed


def _heal_row(r: Dict[str, Any], groups: Dict[str, Any]) -> bool:
    changed = False
    old_tag = r.get("tag")
    norm_tag = normalize_tag(old_tag)
    if old_tag != norm_tag:
        r["tag"] = norm_tag
        changed = True

    grp = groups.get(str(r.get("group") or ""), {})
    is_ctrl = isinstance(grp, dict) and grp.get("scope") == "control"
    if is_sequencing_failed(r) and r.get("tag_source") not in ("人工标注", "标注表"):
        if r.get("tag") != "测序失败":
            r["tag"] = "测序失败"
            r["tag_source"] = "auto"
            changed = True
        cur_note = str(r.get("note") or "").strip()
        legacy_note = any(
            kw in cur_note
            for kw in ("测序失败（", "质控测序失败", "重新送样", "重新反应", "已测序", "建议核查原始峰图")
        )
        if not cur_note or legacy_note:
            new_note = format_sequencing_fail_note(extract_sequencing_fail_reason(r), is_control=is_ctrl)
            if r.get("note") != new_note:
                r["note"] = new_note
                changed = True
    elif (
        is_no_hit(r)
        and not str(r.get("note") or "").strip()
        and r.get("tag") in ("待判断", "未匹配", "测序失败")
        and r.get("tag_source") not in ("人工标注", "标注表")
    ):
        before = (r.get("tag"), r.get("note"), r.get("tag_source"))
        prefill_no_hit_row(r, is_control=is_ctrl)
        if (r.get("tag"), r.get("note"), r.get("tag_source")) != before:
            changed = True

    if "original_code" not in r:
        raw_obj = r.get("raw")
        raw_ocode = str(raw_obj.get("原始编号") or "").strip() if isinstance(raw_obj, dict) else ""
        if raw_ocode:
            r["original_code"] = raw_ocode
        else:
            src_sid = str(r.get("source_sample_id") or "").strip()
            qval = str(r.get("query") or "").strip()
            rid = str(r.get("id") or "").strip()
            r["original_code"] = (
                src_sid
                if src_sid and src_sid != qval and src_sid != rid and not re.fullmatch(r"R\d{6}", src_sid)
                else ""
            )
        changed = True

    new_flags = FS.compute_flags(r)
    if r.get("flags") != new_flags:
        r["flags"] = new_flags
        changed = True
    return changed


def heal_project_defaults(project: Dict[str, Any]) -> bool:
    """加载旧项目时自动自愈占位默认值、未识别质控组、旧标签与测序失败预填（不覆盖人工改动）。"""
    changed = False
    meta = project.get("meta")
    if isinstance(meta, dict):
        changed = _heal_meta(meta) or changed
    groups = project.get("groups")
    rows = project.get("rows")
    if isinstance(groups, dict):
        changed = _heal_groups(groups, rows if isinstance(rows, list) else None) or changed
    if isinstance(rows, list) and isinstance(groups, dict):
        for r in rows:
            if isinstance(r, dict):
                changed = _heal_row(r, groups) or changed
    return changed


class ProjectStore:
    """按 project_id 细粒度加锁的项目存储仓库（替代原全局大锁）。"""

    def __init__(self, storage_root: Optional[Path] = None) -> None:
        self.storage_root = Path(storage_root) if storage_root is not None else get_storage_root()
        self.projects_dir = self.storage_root / "projects"
        self.current_file = self.projects_dir / "current.txt"
        self._meta_lock = threading.RLock()
        self._project_locks: Dict[str, threading.RLock] = {}

    def lock_for(self, project_id: str) -> threading.RLock:
        with self._meta_lock:
            lock = self._project_locks.get(project_id)
            if lock is None:
                lock = threading.RLock()
                self._project_locks[project_id] = lock
            return lock

    def project_path(self, project_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", project_id):
            raise ValueError("无效的项目编号")
        return self.projects_dir / f"{project_id}.json"

    def list_projects(self) -> List[Dict[str, Any]]:
        if not self.projects_dir.is_dir():
            return []
        current_id = self.current_id()
        items: List[Dict[str, Any]] = []
        for path in sorted(self.projects_dir.glob("*.json")):
            if not re.fullmatch(r"[a-f0-9]{32}", path.stem):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                meta = data.get("meta", {})
                items.append(
                    {
                        "id": data["project_id"],
                        "title": meta.get("title") or data.get("source_name") or path.stem,
                        "species": meta.get("species", ""),
                        "source_name": data.get("source_name", ""),
                        "source_sangon_order": data.get("source_sangon_order", ""),
                        "rows": len(data.get("rows", [])),
                        "created": data.get("created", ""),
                        "modified": data.get("modified", ""),
                        "current": data["project_id"] == current_id,
                    }
                )
            except (OSError, json.JSONDecodeError, KeyError) as exc:
                logger.warning("读取检测报告项目摘要失败 (%s): %s", path.name, exc)
        items.sort(key=lambda x: str(x.get("modified") or ""), reverse=True)
        return items

    def current_id(self) -> str:
        if self.current_file.is_file():
            val = self.current_file.read_text(encoding="utf-8").strip()
            if re.fullmatch(r"[a-f0-9]{32}", val) and (self.projects_dir / f"{val}.json").is_file():
                return val
        return ""

    def set_current(self, project_id: str) -> Dict[str, Any]:
        loaded = self.load(project_id)
        atomic_write_text(self.current_file, project_id)
        return loaded

    def load(self, project_id: Optional[str] = None) -> Dict[str, Any]:
        pid = project_id or self.current_id()
        if not pid:
            raise ValueError("请先导入原始表格或载入示例项目")
        with self.lock_for(pid):
            path = self.project_path(pid)
            if not path.is_file():
                raise ValueError("找不到指定的检测报告项目")
            project: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            if heal_project_defaults(project):
                atomic_write_text(path, json.dumps(project, ensure_ascii=False, indent=2) + "\n")
            return project

    def load_optional(self, project_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        try:
            return self.load(project_id)
        except ValueError:
            return None

    def save(self, project: Dict[str, Any], set_as_current: bool = True) -> Dict[str, Any]:
        pid = str(project["project_id"])
        with self.lock_for(pid):
            project["modified"] = now_iso()
            path = self.project_path(pid)
            atomic_write_text(path, json.dumps(project, ensure_ascii=False, indent=2) + "\n")
            if set_as_current:
                atomic_write_text(self.current_file, pid)
            return project

    def load_demo(self) -> Dict[str, Any]:
        demo_path = get_resource_dir() / "demo.json"
        raw = json.loads(demo_path.read_text(encoding="utf-8"))
        raw["project_id"] = uuid.uuid4().hex
        raw["created"] = now_iso()
        raw["modified"] = now_iso()
        raw.setdefault("photos", [])
        raw.setdefault("taxon_names", {})
        raw.setdefault("genus_names", {})
        raw.setdefault("report_edits", {})
        raw.setdefault("summary_manual", {})
        raw.setdefault("knowledge", {"interpretation": "", "limitations": "", "recommendations": "", "references": [], "reference_mode": "cited", "approved": False, "basis": ""})
        raw.setdefault("audit", []).append({"time": now_iso(), "action": "载入内置示例项目"})
        return self.save(raw)

    def delete_project(self, project_id: str, confirm_suffix: str) -> None:
        if not re.fullmatch(r"[a-f0-9]{32}", project_id):
            raise ValueError("无效项目编号")
        if str(confirm_suffix or "").strip().lower() != project_id[-6:].lower():
            raise ValueError("确认码不正确：请输入项目编号末 6 位")
        with self.lock_for(project_id):
            path = self.project_path(project_id)
            if not path.is_file():
                raise ValueError("找不到要删除的项目")
            path.unlink()
            photos_dir = self.storage_root / "photos" / project_id
            if photos_dir.is_dir():
                for child in photos_dir.iterdir():
                    if child.is_file():
                        child.unlink()
                try:
                    photos_dir.rmdir()
                except OSError:
                    pass
            if self.current_file.is_file() and self.current_file.read_text(encoding="utf-8").strip() == project_id:
                remaining = self.list_projects()
                if remaining:
                    atomic_write_text(self.current_file, remaining[0]["id"])
                else:
                    self.current_file.unlink()

    def build_snapshot(
        self,
        project: Optional[Dict[str, Any]],
        bridge: Optional[AB.ReplyBridge] = None,
    ) -> Dict[str, Any]:
        if project is None:
            return {"project": None, "stats": None, "release_errors": []}
        return {
            "project": project,
            "stats": compute_stats(project, bridge=bridge),
            "release_errors": release_errors(project, bridge=bridge),
        }

    def copy_project(self, project: Dict[str, Any]) -> Dict[str, Any]:
        return copy.deepcopy(project)
