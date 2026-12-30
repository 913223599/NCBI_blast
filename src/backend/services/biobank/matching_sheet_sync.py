# -*- coding: utf-8 -*-
"""
配型谱在线双工作表同步引擎 (`matching_sheet_sync.py`)：
- 导出标准化双工作表结构（`配型明细` 长表主同步表 + `配型矩阵` 二维总览表）；
- 生成可一键导入腾讯文档或本地浏览的标准 `.xlsx` 工作簿；
- 通过 `TencentDocsSheetDBSession` 或本地 `.xlsx` 通道原子推送更新至远端并回写指纹。
"""
from __future__ import annotations

import io
import json
import logging
import re
import sqlite3
import uuid
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .connectors.base import TabularDataset
from .connectors.tencent_docs_browser import TencentDocsBrowserConnector
from .matching_analytics import normalize_assay_date, resolve_pair_consensus
from .matching_store import MatchingStore
from .strain_sheet_normalizer import (
    ALL_MATCHING_SHEETS_ID,
    BUILTIN_GENUS_RULES,
    BUILTIN_PHAGE_GENUS_RULES,
    compute_normalized_fingerprint,
    is_matching_detail_sheet,
    is_matching_matrix_grid,
    is_matching_matrix_sheet_title,
    is_matching_summary_sheet_title,
    is_summary_sheet_title,
)
from .sync_conflict_guard import build_matching_conflict_samples
from .tencent_docs_sheet_db import CellUpdate, RemoteSheetWriteError, TencentDocsSheetDBSession

logger = logging.getLogger(__name__)

_SYNC_CELL_BATCH_SIZE = 1000

MATCHING_DETAIL_SHEET_NAME = "配型明细"
MATCHING_MATRIX_SHEET_NAME = "配型矩阵"
MATCHING_SUMMARY_SHEET_NAME = "配型汇总"
MATCHING_DETAIL_SUFFIX = "-明细"
MATCHING_MATRIX_SUFFIX = "-矩阵"
MATCHING_SUMMARY_SUFFIX = "-汇总"

EXPORT_MODE_COMPACT_MATRIX = "compact_matrix"
EXPORT_MODE_ARCHIVE_FULL = "archive_full"

MATCHING_SUMMARY_HEADERS: Tuple[str, ...] = (
    "噬菌体编号",
    "宿主菌编号",
    "测定方法",
    "点滴等级",
    "裂解评分",
    "表型标记",
    "测定次数",
    "复测提示",
    "最近测定日期",
    "扩展指标与备注",
)

MATCHING_SUMMARY_EXAMPLE_ROW: Tuple[str, ...] = (
    "示例：SMPS0001",
    "SMBS0001",
    "spot",
    "CL",
    "5",
    "",
    "1",
    "",
    "2026-12-07",
    "此示例行仅作格式参考",
)

_EXCEL_INVALID_SHEET_CHARS_RE = re.compile(r"[\\/*?:\[\]]+")
_BACTERIA_CODE_PREFIX_RE = re.compile(r"^([A-Z]{2}B[A-Z]|ZJ)")
_PHAGE_CODE_PREFIX_RE = re.compile(r"^([A-Z]{2}P[A-Z])")

MATCHING_DETAIL_HEADERS: Tuple[str, ...] = (
    "噬菌体编号",
    "噬菌体原编号",
    "宿主菌编号",
    "宿主菌原编号",
    "宿主物种",
    "测定方法",
    "点滴等级",
    "裂解评分",
    "EOP",
    "噬斑直径(mm)",
    "晕环直径(mm)",
    "MOI",
    "复孔序号",
    "测定日期",
    "操作员",
    "备注",
    "所属面板",
    "表型标记",
    "读板时点",
)

MATCHING_DETAIL_EXAMPLE_ROW: Tuple[str, ...] = (
    "示例：SMPS0001",
    "HP001",
    "SMBS0001",
    "ORIG-001",
    "沙门氏菌",
    "spot",
    "CL",
    "5",
    "1.0",
    "3.2",
    "",
    "0.1",
    "1",
    "2026-12-07",
    "LabUser",
    "此示例行同步时自动跳过",
    "默认配型面板",
    "",
    "24h",
)

_EMPTY_DEFAULT_SHEET_TITLES = frozenset({"sheet1", "工作表1", "工作表 1"})


def _fmt_num(val: Any) -> str:
    if val is None or val == "":
        return ""
    if isinstance(val, int) and not isinstance(val, bool):
        return str(val)
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if num.is_integer():
        return str(int(num))
    return f"{num:g}"


_EMPTY_PLACEHOLDERS = frozenset({"-", "—", "--", "无", "n/a", "na", "null", "none"})


def _extract_original_code(strain_val: Any, metadata_raw: Any, sample_code: str) -> str:
    """提取原始分离编号；缺失、占位符或与正式编号重复时返回空串。"""
    meta: Dict[str, Any] = {}
    if isinstance(metadata_raw, dict):
        meta = metadata_raw
    elif isinstance(metadata_raw, str) and metadata_raw.strip():
        try:
            parsed = json.loads(metadata_raw)
            if isinstance(parsed, dict):
                meta = parsed
        except ValueError:
            meta = {}

    candidates = [
        meta.get("phageOriginalCode"),
        meta.get("originalCode"),
        meta.get("original_code"),
        meta.get("hostOriginalCode"),
        strain_val,
    ]
    code_lower = sample_code.strip().lower()
    for raw in candidates:
        text = str(raw or "").strip()
        if not text:
            continue
        if text.lower() in _EMPTY_PLACEHOLDERS:
            continue
        if code_lower and text.lower() == code_lower:
            continue
        return text
    return ""


def _fetch_records_and_panels_lookup(
    db_path: Path | str,
) -> Tuple[Dict[str, Dict[str, str]], Dict[str, Dict[str, str]], Dict[str, str]]:
    """读取 records (id 与编号/名称双向映射) 及 matching_panels 名称映射。"""
    rec_map: Dict[str, Dict[str, str]] = {}
    token_map: Dict[str, Dict[str, str]] = {}
    name_fallback_map: Dict[str, Dict[str, str]] = {}
    panel_map: Dict[str, str] = {}
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "records" in tables:
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(records)").fetchall()
            }
            select_cols = ["id", "name", "sample_code", "species"]
            for opt_col in ("strain", "metadata"):
                if opt_col in cols:
                    select_cols.append(opt_col)
            query = f"SELECT {', '.join(select_cols)} FROM records"
            for row in conn.execute(query).fetchall():
                sample_code = str(row["sample_code"] or "").strip()
                name = str(row["name"] or "").strip()
                info = {
                    "id": str(row["id"]),
                    "sample_code": sample_code,
                    "name": name,
                    "species": str(row["species"] or "").strip(),
                    "original_code": _extract_original_code(
                        row["strain"] if "strain" in cols else None,
                        row["metadata"] if "metadata" in cols else None,
                        sample_code,
                    ),
                }
                rec_map[info["id"]] = info
                if sample_code:
                    token_map.setdefault(sample_code.lower(), info)
                if name:
                    name_fallback_map.setdefault(name.lower(), info)
            for key, info in name_fallback_map.items():
                token_map.setdefault(key, info)
        if "matching_panels" in tables:
            for row in conn.execute("SELECT id, name FROM matching_panels").fetchall():
                panel_map[str(row["id"])] = str(row["name"] or "").strip()
    return rec_map, token_map, panel_map


def _resolve_record_info(
    raw_id: str,
    raw_name: Any,
    rec_map: Mapping[str, Mapping[str, str]],
    token_map: Mapping[str, Mapping[str, str]],
) -> Mapping[str, str]:
    direct = rec_map.get(raw_id)
    if direct:
        return direct
    id_token = raw_id[4:] if raw_id.startswith("ext:") else raw_id
    for cand in (id_token, str(raw_name or "").strip()):
        key = cand.strip().lower()
        if key and key in token_map:
            return token_map[key]
    return {}


def _load_genus_classification_index(db_path: Path | str) -> Dict[str, Any]:
    """构建属码、噬菌体属码及物种关键词的统一分类索引。"""
    bacteria_code_to_meta: Dict[str, Tuple[str, str]] = {}
    phage_to_bacteria: Dict[str, str] = {}
    cn_to_code: Dict[str, str] = {}
    keyword_pairs: List[Tuple[str, str]] = []

    for code, cn, latin, sheet_title in BUILTIN_GENUS_RULES:
        b_code = code.strip().upper()
        prefix = (sheet_title or b_code).strip()
        label = cn.strip() or prefix
        bacteria_code_to_meta[b_code] = (prefix, label)
        if label:
            cn_to_code[label] = b_code
            keyword_pairs.append((label.lower(), b_code))
            if label.endswith("属") and len(label) > 2:
                keyword_pairs.append((label[:-1].lower(), b_code))
        if latin and latin.strip():
            keyword_pairs.append((latin.strip().lower(), b_code))

    for p_code, p_cn, _latin, _sheet in BUILTIN_PHAGE_GENUS_RULES:
        pu = p_code.strip().upper()
        mapped_b = cn_to_code.get(p_cn.strip()) or (
            f"{pu[:2]}B{pu[3]}" if len(pu) == 4 and pu[2] == "P" else ""
        )
        if mapped_b:
            phage_to_bacteria[pu] = mapped_b

    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "biobank_genus_rules" in tables:
            for row in conn.execute("SELECT genus_code, genus_cn, genus_latin, sheet_name FROM biobank_genus_rules").fetchall():
                raw_code = str(row["genus_code"] or "").strip().upper()
                raw_cn = str(row["genus_cn"] or "").strip()
                raw_latin = str(row["genus_latin"] or "").strip()
                raw_sheet = str(row["sheet_name"] or "").strip()
                if not raw_code:
                    continue
                if len(raw_code) == 4 and raw_code[2] == "P":
                    mapped_b = cn_to_code.get(raw_cn) or f"{raw_code[:2]}B{raw_code[3]}"
                    phage_to_bacteria[raw_code] = mapped_b
                    continue
                prefix = raw_sheet or ("杂菌" if raw_code == "ZJ" else raw_code)
                label = raw_cn or prefix
                bacteria_code_to_meta.setdefault(raw_code, (prefix, label))
                if raw_cn:
                    cn_to_code.setdefault(raw_cn, raw_code)
                    keyword_pairs.append((raw_cn.lower(), raw_code))
                    if raw_cn.endswith("属") and len(raw_cn) > 2:
                        keyword_pairs.append((raw_cn[:-1].lower(), raw_code))
                if raw_latin:
                    keyword_pairs.append((raw_latin.lower(), raw_code))

    unique_keywords = sorted(set(keyword_pairs), key=lambda item: len(item[0]), reverse=True)
    return {
        "bacteria_code_to_meta": bacteria_code_to_meta,
        "phage_to_bacteria": phage_to_bacteria,
        "species_keywords": unique_keywords,
    }


def _sanitize_excel_sheet_prefix(text: str) -> str:
    cleaned = _EXCEL_INVALID_SHEET_CHARS_RE.sub("", text or "").strip()
    max_prefix = 31 - len(MATCHING_DETAIL_SUFFIX)
    return cleaned[:max_prefix].strip()


def format_species_sheet_names(sheet_prefix: str) -> Tuple[str, str]:
    """生成不超过 Excel 31 字符限制的 `<前缀>-明细` 与 `<前缀>-矩阵` 名称。"""
    max_prefix = 31 - max(len(MATCHING_DETAIL_SUFFIX), len(MATCHING_MATRIX_SUFFIX), len(MATCHING_SUMMARY_SUFFIX))
    prefix = _EXCEL_INVALID_SHEET_CHARS_RE.sub("", sheet_prefix or "").strip()[:max_prefix].strip()
    if not prefix:
        prefix = "未分类"
    return f"{prefix}{MATCHING_DETAIL_SUFFIX}", f"{prefix}{MATCHING_MATRIX_SUFFIX}"


def format_species_summary_sheet_name(sheet_prefix: str) -> str:
    """生成不超过 Excel 31 字符限制的 `<前缀>-汇总` 工作表名。"""
    max_prefix = 31 - max(len(MATCHING_DETAIL_SUFFIX), len(MATCHING_MATRIX_SUFFIX), len(MATCHING_SUMMARY_SUFFIX))
    prefix = _EXCEL_INVALID_SHEET_CHARS_RE.sub("", sheet_prefix or "").strip()[:max_prefix].strip()
    if not prefix:
        prefix = "未分类"
    return f"{prefix}{MATCHING_SUMMARY_SUFFIX}"


def resolve_assay_genus_group(
    assay: Mapping[str, Any],
    p_rec: Mapping[str, str],
    h_rec: Mapping[str, str],
    genus_index: Mapping[str, Any],
) -> Tuple[str, str, str]:
    """按宿主编号属码 -> 宿主物种关键词 -> 噬菌体属码 -> 安全物种名/未分类解析分组。"""
    b_meta: Mapping[str, Tuple[str, str]] = genus_index["bacteria_code_to_meta"]
    p_to_b: Mapping[str, str] = genus_index["phage_to_bacteria"]
    sp_keywords: Sequence[Tuple[str, str]] = genus_index["species_keywords"]

    host_candidates = [
        h_rec.get("sample_code") or "",
        str(assay.get("host_name") or ""),
        str(assay.get("host_strain_id") or ""),
    ]
    for cand in host_candidates:
        upper = cand.strip().upper()
        m = _BACTERIA_CODE_PREFIX_RE.match(upper)
        if m:
            code = m.group(1)
            prefix, label = b_meta.get(code, ("杂菌" if code == "ZJ" else code, code))
            return code, label, prefix

    host_species = str(assay.get("host_species") or h_rec.get("species") or "").strip()
    host_sp_lower = host_species.lower()
    if host_sp_lower:
        for kw, b_code in sp_keywords:
            if kw and kw in host_sp_lower:
                prefix, label = b_meta.get(b_code, (b_code, host_species))
                return b_code, label, prefix

    phage_candidates = [
        p_rec.get("sample_code") or "",
        str(assay.get("phage_name") or ""),
        str(assay.get("phage_sample_id") or ""),
    ]
    for cand in phage_candidates:
        upper = cand.strip().upper()
        pm = _PHAGE_CODE_PREFIX_RE.match(upper)
        if pm:
            p_code = pm.group(1)
            b_code = p_to_b.get(p_code) or f"{p_code[:2]}B{p_code[3]}"
            prefix, label = b_meta.get(b_code, (b_code, b_code))
            return b_code, label, prefix

    if host_species:
        safe_prefix = _sanitize_excel_sheet_prefix(host_species)
        if safe_prefix:
            return f"SP::{safe_prefix}", host_species, safe_prefix

    return "UNCLASSIFIED", "未分类", "未分类"


def _assay_sort_key(
    item: Mapping[str, Any],
    rec_map: Mapping[str, Mapping[str, str]],
    token_map: Mapping[str, Mapping[str, str]],
) -> Tuple[str, str, str, int, str]:
    p_info = _resolve_record_info(
        str(item.get("phage_sample_id") or "").strip(),
        item.get("phage_name"),
        rec_map,
        token_map,
    )
    h_info = _resolve_record_info(
        str(item.get("host_strain_id") or "").strip(),
        item.get("host_name"),
        rec_map,
        token_map,
    )
    p_tok = p_info.get("sample_code") or str(item.get("phage_name") or item.get("phage_sample_id") or "")
    h_tok = h_info.get("sample_code") or str(item.get("host_name") or "")
    return (
        p_tok,
        h_tok,
        str(item.get("assay_date") or "").strip(),
        int(item.get("replicate_index") or 1),
        str(item.get("id") or ""),
    )


def _format_single_detail_row(
    assay: Mapping[str, Any],
    rec_map: Mapping[str, Mapping[str, str]],
    token_map: Mapping[str, Mapping[str, str]],
    panel_map: Mapping[str, str],
) -> List[str]:
    pid = str(assay.get("phage_sample_id") or "").strip()
    hid = str(assay.get("host_strain_id") or "").strip()
    p_rec = _resolve_record_info(pid, assay.get("phage_name"), rec_map, token_map)
    h_rec = _resolve_record_info(hid, assay.get("host_name"), rec_map, token_map)

    fallback_phage = str(
        assay.get("phage_name") or p_rec.get("name") or (pid[4:] if pid.startswith("ext:") else pid)
    ).strip()
    fallback_host = str(assay.get("host_name") or h_rec.get("name") or "").strip()

    phage_code = p_rec.get("sample_code") or fallback_phage
    phage_orig = p_rec.get("original_code") or ""
    host_code = h_rec.get("sample_code") or fallback_host
    host_orig = h_rec.get("original_code") or ""
    host_species = str(assay.get("host_species") or h_rec.get("species") or "").strip()
    cond_dict: Dict[str, Any] = {}
    raw_cond = assay.get("condition")
    if isinstance(raw_cond, Mapping):
        cond_dict = dict(raw_cond)
    elif isinstance(assay.get("condition_json"), str) and str(assay.get("condition_json") or "").strip():
        try:
            parsed_cond = json.loads(str(assay.get("condition_json")))
            if isinstance(parsed_cond, dict):
                cond_dict = parsed_cond
        except ValueError:
            cond_dict = {}
    flag_parts: List[str] = []
    if cond_dict.get("has_halo"):
        flag_parts.append("H")
    if cond_dict.get("is_turbid"):
        flag_parts.append("T")
    phenotype_flags = ",".join(flag_parts)
    read_timepoint = str(cond_dict.get("read_timepoint") or "").strip()

    return [
        phage_code,
        phage_orig,
        host_code,
        host_orig,
        host_species,
        str(assay.get("assay_type") or "spot").strip() or "spot",
        str(assay.get("spot_grade") or "").strip(),
        _fmt_num(assay.get("lysis_score")),
        _fmt_num(assay.get("eop")),
        _fmt_num(assay.get("plaque_diameter_mm")),
        _fmt_num(assay.get("halo_diameter_mm")),
        _fmt_num(assay.get("moi")),
        str(int(assay.get("replicate_index") or 1)),
        str(assay.get("assay_date") or "").strip(),
        str(assay.get("operator") or "").strip(),
        str(assay.get("notes") or "").strip(),
        panel_map.get(str(assay.get("panel_id") or ""), ""),
        phenotype_flags,
        read_timepoint,
    ]


def _build_detail_rows_and_normalized(
    assays: Sequence[Mapping[str, Any]],
    rec_map: Mapping[str, Mapping[str, str]],
    token_map: Mapping[str, Mapping[str, str]],
    panel_map: Mapping[str, str],
    *,
    scope: str,
) -> Tuple[List[List[str]], List[Dict[str, Any]]]:
    sorted_assays = sorted(assays, key=lambda item: _assay_sort_key(item, rec_map, token_map))
    detail_rows = [
        _format_single_detail_row(assay, rec_map, token_map, panel_map)
        for assay in sorted_assays
    ]

    from .sync_pipeline import _normalize_assay_long_rows

    dataset = TabularDataset(
        headers=list(MATCHING_DETAIL_HEADERS),
        rows=detail_rows,
        source_label=MATCHING_DETAIL_SHEET_NAME,
    )
    normalized_rows = _normalize_assay_long_rows(dataset, None, scope, None)
    return detail_rows, normalized_rows


def _build_matrix_sheet_grid(
    assays: Sequence[Mapping[str, Any]],
    rec_map: Optional[Mapping[str, Mapping[str, str]]] = None,
    token_map: Optional[Mapping[str, Mapping[str, str]]] = None,
) -> Tuple[List[str], List[List[str]]]:
    """根据测定数据构造直观的 `噬菌体 × 宿主菌` 二维矩阵表（按统一最新共识口径输出）。"""
    if not assays:
        return ["噬菌体 \\ 宿主菌", "示例：SMBS0001"], [["示例：SMPS0001", "CL"]]

    resolved_rec_map = rec_map or {}
    resolved_token_map = token_map or {}
    phage_labels: Dict[str, str] = {}
    host_labels: Dict[str, str] = {}
    cell_buckets: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}

    for assay in assays:
        pid = str(assay.get("phage_sample_id") or "").strip()
        hid = str(assay.get("host_strain_id") or "").strip()
        p_rec = _resolve_record_info(pid, assay.get("phage_name"), resolved_rec_map, resolved_token_map)
        h_rec = _resolve_record_info(hid, assay.get("host_name"), resolved_rec_map, resolved_token_map)
        p_key = p_rec.get("sample_code") or str(assay.get("phage_name") or pid)
        h_key = h_rec.get("sample_code") or str(assay.get("host_name") or hid)
        phage_labels[p_key] = p_key
        host_labels[h_key] = h_key
        pair = (p_key, h_key)
        cell_buckets.setdefault(pair, []).append(assay)

    sorted_phages = sorted(phage_labels.keys())
    sorted_hosts = sorted(host_labels.keys())
    matrix_headers = ["噬菌体 \\ 宿主菌", *sorted_hosts]
    matrix_rows: List[List[str]] = []
    for p_key in sorted_phages:
        row_vals = [p_key]
        for h_key in sorted_hosts:
            cell_assays = cell_buckets.get((p_key, h_key))
            if not cell_assays:
                row_vals.append("")
                continue
            consensus = resolve_pair_consensus(cell_assays)
            row_vals.append(str(consensus["compact_grade"] or ""))
        matrix_rows.append(row_vals)
    return matrix_headers, matrix_rows


def _collect_pair_extension_notes(pair_assays: Sequence[Mapping[str, Any]], latest_row: Optional[Mapping[str, Any]]) -> str:
    """抽取配对组中的扩展指标（EOP/噬斑/晕环/MOI/生长抑制）与备注，紧凑展示于汇总表。"""
    ref_list = [latest_row, *reversed(pair_assays)] if latest_row is not None else list(reversed(pair_assays))
    metrics_parts: List[str] = []
    metric_specs = (
        ("eop", "EOP", ""),
        ("plaque_diameter_mm", "噬斑", "mm"),
        ("halo_diameter_mm", "晕环", "mm"),
        ("moi", "MOI", ""),
        ("growth_inhibition_pct", "抑制率", "%"),
        ("auc_ratio", "AUC比", ""),
    )
    for col, label, unit in metric_specs:
        for row in ref_list:
            val = row.get(col)
            if val is not None and val != "":
                metrics_parts.append(f"{label}={_fmt_num(val)}{unit}")
                break

    if any(str(r.get("od_curve_json") or "").strip() for r in pair_assays):
        metrics_parts.append("含OD曲线")

    seen_notes: set[str] = set()
    note_texts: List[str] = []
    for row in reversed(pair_assays):
        note = str(row.get("notes") or "").strip()
        if note and note not in seen_notes:
            seen_notes.add(note)
            note_texts.append(note)

    all_parts = [*metrics_parts, *note_texts]
    return "; ".join(all_parts)


def _build_summary_rows(
    assays: Sequence[Mapping[str, Any]],
    rec_map: Mapping[str, Mapping[str, str]],
    token_map: Mapping[str, Mapping[str, str]],
    *,
    include_negatives: bool = False,
) -> List[List[str]]:
    """按 (噬菌体, 宿主) 汇总当前有效配型共识；默认过滤无扩展指标与冲突的纯阴性 `- / 0` 记录。"""
    if not assays:
        return []

    buckets: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
    for assay in assays:
        pid = str(assay.get("phage_sample_id") or "").strip()
        hid = str(assay.get("host_strain_id") or "").strip()
        p_rec = _resolve_record_info(pid, assay.get("phage_name"), rec_map, token_map)
        h_rec = _resolve_record_info(hid, assay.get("host_name"), rec_map, token_map)
        p_key = p_rec.get("sample_code") or str(assay.get("phage_name") or (pid[4:] if pid.startswith("ext:") else pid))
        h_key = h_rec.get("sample_code") or str(assay.get("host_name") or hid)
        if not p_key or not h_key:
            continue
        buckets.setdefault((p_key, h_key), []).append(assay)

    summary_rows: List[List[str]] = []
    for (p_key, h_key) in sorted(buckets.keys()):
        pair_assays = buckets[(p_key, h_key)]
        consensus = resolve_pair_consensus(pair_assays)
        latest = consensus.get("latest_row")
        ext_summary = _collect_pair_extension_notes(pair_assays, latest)

        if (
            not include_negatives
            and not consensus["is_positive"]
            and not consensus["has_halo"]
            and not consensus["is_turbid"]
            and not ext_summary
            and not consensus["has_conflict"]
        ):
            continue

        flags_parts: List[str] = []
        if consensus["has_halo"]:
            flags_parts.append("H")
        if consensus["is_turbid"]:
            flags_parts.append("T")
        conflict_tip = (
            f"复测变化(最高{_fmt_num(consensus['max_lysis_score'])})"
            if consensus["has_conflict"]
            else ""
        )
        assay_type = str((latest or {}).get("assay_type") or "spot").strip() or "spot"
        summary_rows.append(
            [
                p_key,
                h_key,
                assay_type,
                str(consensus["spot_grade"] or ""),
                _fmt_num(consensus["lysis_score"]),
                ",".join(flags_parts),
                str(consensus["assay_count"]),
                conflict_tip,
                str(consensus["latest_assay_date"] or ""),
                ext_summary,
            ]
        )
    return summary_rows


def _build_species_groups(
    assays: Sequence[Mapping[str, Any]],
    rec_map: Mapping[str, Mapping[str, str]],
    token_map: Mapping[str, Mapping[str, str]],
    panel_map: Mapping[str, str],
    genus_index: Mapping[str, Any],
    *,
    split_by_species: bool,
    scope: str,
    export_mode: str = EXPORT_MODE_COMPACT_MATRIX,
    include_negatives: bool = False,
    detail_sheet_name: str = MATCHING_DETAIL_SHEET_NAME,
    matrix_sheet_name: str = MATCHING_MATRIX_SHEET_NAME,
    summary_sheet_name: str = MATCHING_SUMMARY_SHEET_NAME,
) -> List[Dict[str, Any]]:
    include_full_detail = export_mode == EXPORT_MODE_ARCHIVE_FULL
    if not split_by_species:
        detail_rows = (
            _build_detail_rows_and_normalized(assays, rec_map, token_map, panel_map, scope=scope)[0]
            if include_full_detail
            else []
        )
        m_headers, m_rows = _build_matrix_sheet_grid(assays, rec_map, token_map)
        s_rows = _build_summary_rows(assays, rec_map, token_map, include_negatives=include_negatives)
        return [
            {
                "group_code": "ALL",
                "group_label": "全库配型",
                "sheet_prefix": matrix_sheet_name if export_mode == EXPORT_MODE_COMPACT_MATRIX else detail_sheet_name,
                "export_mode": export_mode,
                "detail_sheet_name": detail_sheet_name,
                "matrix_sheet_name": matrix_sheet_name,
                "summary_sheet_name": summary_sheet_name,
                "detail_headers": list(MATCHING_DETAIL_HEADERS),
                "detail_rows": detail_rows,
                "matrix_headers": m_headers,
                "matrix_rows": m_rows,
                "summary_headers": list(MATCHING_SUMMARY_HEADERS),
                "summary_rows": s_rows,
                "assay_count": len(assays),
                "summary_count": len(s_rows),
                "matrix_phages": max(0, len(m_rows)) if assays else 0,
                "matrix_hosts": max(0, len(m_headers) - 1) if assays else 0,
            }
        ]

    if not assays:
        m_headers, m_rows = _build_matrix_sheet_grid([], rec_map, token_map)
        d_title, m_title = format_species_sheet_names("SMBS")
        s_title = format_species_summary_sheet_name("SMBS")
        return [
            {
                "group_code": "SMBS",
                "group_label": "沙门氏菌",
                "sheet_prefix": "SMBS",
                "export_mode": export_mode,
                "detail_sheet_name": d_title,
                "matrix_sheet_name": m_title,
                "summary_sheet_name": s_title,
                "detail_headers": list(MATCHING_DETAIL_HEADERS),
                "detail_rows": [],
                "matrix_headers": m_headers,
                "matrix_rows": m_rows,
                "summary_headers": list(MATCHING_SUMMARY_HEADERS),
                "summary_rows": [],
                "assay_count": 0,
                "summary_count": 0,
                "matrix_phages": 0,
                "matrix_hosts": 0,
            }
        ]

    buckets: Dict[str, Dict[str, Any]] = {}
    for assay in sorted(assays, key=lambda item: _assay_sort_key(item, rec_map, token_map)):
        pid = str(assay.get("phage_sample_id") or "").strip()
        hid = str(assay.get("host_strain_id") or "").strip()
        p_rec = _resolve_record_info(pid, assay.get("phage_name"), rec_map, token_map)
        h_rec = _resolve_record_info(hid, assay.get("host_name"), rec_map, token_map)
        g_code, g_label, sheet_prefix = resolve_assay_genus_group(assay, p_rec, h_rec, genus_index)
        bucket = buckets.setdefault(
            g_code,
            {
                "group_code": g_code,
                "group_label": g_label,
                "sheet_prefix": sheet_prefix,
                "assays": [],
            },
        )
        bucket["assays"].append(assay)

    ordered_keys = sorted(
        buckets.keys(),
        key=lambda code: (1 if code == "UNCLASSIFIED" else 0, code),
    )
    groups: List[Dict[str, Any]] = []
    used_detail_titles: set[str] = set()
    for g_code in ordered_keys:
        bucket = buckets[g_code]
        g_assays: List[Mapping[str, Any]] = bucket["assays"]
        d_title, m_title = format_species_sheet_names(bucket["sheet_prefix"])
        s_title = format_species_summary_sheet_name(bucket["sheet_prefix"])
        if d_title in used_detail_titles:
            suffix_idx = 2
            while True:
                cand_prefix = f"{bucket['sheet_prefix'][:18]}_{suffix_idx}"
                d_title, m_title = format_species_sheet_names(cand_prefix)
                s_title = format_species_summary_sheet_name(cand_prefix)
                if d_title not in used_detail_titles:
                    break
                suffix_idx += 1
        used_detail_titles.add(d_title)

        g_detail_rows = (
            [_format_single_detail_row(item, rec_map, token_map, panel_map) for item in g_assays]
            if include_full_detail
            else []
        )
        m_headers, m_rows = _build_matrix_sheet_grid(g_assays, rec_map, token_map)
        s_rows = _build_summary_rows(g_assays, rec_map, token_map, include_negatives=include_negatives)
        groups.append(
            {
                "group_code": g_code,
                "group_label": bucket["group_label"],
                "sheet_prefix": bucket["sheet_prefix"],
                "export_mode": export_mode,
                "detail_sheet_name": d_title,
                "matrix_sheet_name": m_title,
                "summary_sheet_name": s_title,
                "detail_headers": list(MATCHING_DETAIL_HEADERS),
                "detail_rows": g_detail_rows,
                "matrix_headers": m_headers,
                "matrix_rows": m_rows,
                "summary_headers": list(MATCHING_SUMMARY_HEADERS),
                "summary_rows": s_rows,
                "assay_count": len(g_assays),
                "summary_count": len(s_rows),
                "matrix_phages": len(m_rows),
                "matrix_hosts": max(0, len(m_headers) - 1),
            }
        )
    return groups


def build_matching_export_tables(
    db_path: Path | str,
    *,
    panel_id: Optional[str] = None,
    include_existing_data: bool = True,
    scope: str = "matching_remote",
    split_by_species: bool = True,
    export_mode: str = EXPORT_MODE_COMPACT_MATRIX,
    include_negatives: bool = False,
) -> Dict[str, Any]:
    """生成配型导出工作表；默认采用「矩阵主导 + 紧凑汇总 (compact_matrix)」，可选「archive_full」全量历史明细。"""
    clean_mode = (export_mode or EXPORT_MODE_COMPACT_MATRIX).strip().lower()
    if clean_mode not in {EXPORT_MODE_COMPACT_MATRIX, EXPORT_MODE_ARCHIVE_FULL}:
        raise ValueError(f"不支持的配型导出模式: {export_mode}")

    store = MatchingStore(db_path=db_path)
    assays = store.list_assays(panel_id=panel_id, limit=None) if include_existing_data else []
    rec_map, token_map, panel_map = _fetch_records_and_panels_lookup(db_path)
    genus_index = _load_genus_classification_index(db_path)

    detail_rows, normalized_rows = _build_detail_rows_and_normalized(
        assays,
        rec_map,
        token_map,
        panel_map,
        scope=scope,
    )
    matrix_headers, matrix_rows = _build_matrix_sheet_grid(assays, rec_map, token_map)
    groups = _build_species_groups(
        assays,
        rec_map,
        token_map,
        panel_map,
        genus_index,
        split_by_species=split_by_species,
        scope=scope,
        export_mode=clean_mode,
        include_negatives=include_negatives,
    )

    from .sync_pipeline import _normalize_matching_matrix_datasets

    matrix_normalized_rows, _sheet_counts, _unparsed = (
        _normalize_matching_matrix_datasets(
            [
                {
                    "title": str(g["matrix_sheet_name"]),
                    "headers": list(g["matrix_headers"]),
                    "rows": list(g["matrix_rows"]),
                }
                for g in groups
            ],
            None,
            scope,
            panel_id,
        )
        if assays
        else ([], {}, 0)
    )
    summary_rows_all: List[List[str]] = []
    for grp in groups:
        summary_rows_all.extend(grp["summary_rows"])

    detail_fp = compute_normalized_fingerprint(normalized_rows, target_type="matching_assays")
    matrix_fp = compute_normalized_fingerprint(matrix_normalized_rows, target_type="matching_assays")

    return {
        "export_mode": clean_mode,
        "include_existing_data": include_existing_data,
        "split_by_species": split_by_species,
        "detail_headers": list(MATCHING_DETAIL_HEADERS),
        "detail_rows": detail_rows,
        "summary_headers": list(MATCHING_SUMMARY_HEADERS),
        "summary_rows": summary_rows_all,
        "normalized_rows": normalized_rows,
        "matrix_normalized_rows": matrix_normalized_rows,
        "detail_fingerprint": detail_fp,
        "matrix_fingerprint": matrix_fp,
        "matrix_headers": matrix_headers,
        "matrix_rows": matrix_rows,
        "groups": groups,
        "genus_index": genus_index,
        "assay_count": len(assays),
        "summary_count": len(summary_rows_all),
        "matrix_phages": max(0, len(matrix_rows)) if assays else 0,
        "matrix_hosts": max(0, len(matrix_headers) - 1) if assays else 0,
    }


def _apply_xlsx_header_style(ws: Any, headers: Sequence[str], *, freeze_cell: str) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore[import-untyped]

    ws.freeze_panes = freeze_cell
    fill = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
    font = Font(bold=True, color="0F172A")
    align = Alignment(horizontal="center", vertical="center")
    for col_idx, _ in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = fill
        cell.font = font
        cell.alignment = align


def _write_matching_group_to_workbook(
    wb: Any,
    group: Mapping[str, Any],
    *,
    is_first: bool,
    get_column_letter: Any,
    include_existing_data: bool = True,
) -> None:
    export_mode = str(group.get("export_mode") or EXPORT_MODE_COMPACT_MATRIX)

    def _get_or_create_sheet(title: str, *, take_active: bool) -> Any:
        if take_active and wb.active is not None:
            sheet = wb.active
            sheet.title = title
            return sheet
        return wb.create_sheet(title=title)

    if export_mode == EXPORT_MODE_COMPACT_MATRIX:
        ws_matrix = _get_or_create_sheet(str(group["matrix_sheet_name"]), take_active=is_first)
        matrix_headers = list(group["matrix_headers"])
        ws_matrix.append(matrix_headers)
        _apply_xlsx_header_style(ws_matrix, matrix_headers, freeze_cell="B2")
        for m_row in group["matrix_rows"]:
            ws_matrix.append(m_row)
        for col_idx, header in enumerate(matrix_headers, start=1):
            col_letter = get_column_letter(col_idx)
            ws_matrix.column_dimensions[col_letter].width = (
                18 if col_idx == 1 else max(11, min(18, len(str(header)) + 3))
            )

        ws_summary = wb.create_sheet(title=str(group["summary_sheet_name"]))
        summary_headers = list(group["summary_headers"])
        summary_rows = list(group["summary_rows"])
        ws_summary.append(summary_headers)
        _apply_xlsx_header_style(ws_summary, summary_headers, freeze_cell="A2")
        if not summary_rows and not include_existing_data:
            ws_summary.append(list(MATCHING_SUMMARY_EXAMPLE_ROW))
        else:
            for row in summary_rows:
                ws_summary.append(row)
        for col_idx, header in enumerate(summary_headers, start=1):
            col_letter = get_column_letter(col_idx)
            ws_summary.column_dimensions[col_letter].width = max(12, min(32, len(header) * 2 + 4))
        return

    d_title = str(group["detail_sheet_name"])
    ws_detail = _get_or_create_sheet(d_title, take_active=is_first)
    detail_headers = list(group["detail_headers"])
    detail_rows = list(group["detail_rows"])
    ws_detail.append(detail_headers)
    _apply_xlsx_header_style(ws_detail, detail_headers, freeze_cell="A2")
    if not detail_rows:
        ws_detail.append(list(MATCHING_DETAIL_EXAMPLE_ROW))
    else:
        for row in detail_rows:
            ws_detail.append(row)
    for col_idx, header in enumerate(detail_headers, start=1):
        col_letter = get_column_letter(col_idx)
        ws_detail.column_dimensions[col_letter].width = max(12, min(28, len(header) * 2 + 4))

    ws_matrix = wb.create_sheet(title=str(group["matrix_sheet_name"]))
    matrix_headers = list(group["matrix_headers"])
    ws_matrix.append(matrix_headers)
    _apply_xlsx_header_style(ws_matrix, matrix_headers, freeze_cell="B2")
    for m_row in group["matrix_rows"]:
        ws_matrix.append(m_row)
    for col_idx, header in enumerate(matrix_headers, start=1):
        col_letter = get_column_letter(col_idx)
        ws_matrix.column_dimensions[col_letter].width = (
            18 if col_idx == 1 else max(11, min(18, len(str(header)) + 3))
        )


def build_matching_workbook_xlsx_bytes(
    db_path: Path | str,
    *,
    panel_id: Optional[str] = None,
    include_existing_data: bool = True,
    split_by_species: bool = True,
    export_mode: str = EXPORT_MODE_COMPACT_MATRIX,
    include_negatives: bool = False,
) -> bytes:
    """生成配型工作簿 `.xlsx` 字节流（默认矩阵主导+紧凑汇总，传 export_mode='archive_full' 导出全量明细归档）。"""
    try:
        import openpyxl  # type: ignore[import-untyped]
        from openpyxl.utils import get_column_letter  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError("缺少 openpyxl 依赖，无法生成 .xlsx 在线表格模板") from exc

    tables = build_matching_export_tables(
        db_path,
        panel_id=panel_id,
        include_existing_data=include_existing_data,
        split_by_species=split_by_species,
        export_mode=export_mode,
        include_negatives=include_negatives,
    )

    wb = openpyxl.Workbook()
    for idx, group in enumerate(tables["groups"]):
        _write_matching_group_to_workbook(
            wb,
            group,
            is_first=(idx == 0),
            get_column_letter=get_column_letter,
            include_existing_data=include_existing_data,
        )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _compute_remote_detail_fingerprint(
    connector_id: str,
    connector: Mapping[str, Any],
    detail_live: Mapping[str, Any],
    *,
    detail_sheet_name: str,
    panel_id: Optional[str],
) -> Tuple[int, Optional[str]]:
    """根据远端现存「配型明细」网格计算与本地同口径的归一化指纹。"""
    headers = [str(h or "") for h in (detail_live.get("headers") or [])]
    fmt_grid = detail_live.get("formatted_grid") or detail_live.get("raw_grid") or []
    rows = [list(r) for r in fmt_grid[1:]] if len(fmt_grid) > 1 else []
    if not headers or not rows:
        return 0, None

    from .sync_pipeline import _normalize_assay_long_rows

    dataset = TabularDataset(headers=headers, rows=rows, source_label=detail_sheet_name)
    mapping_profile = dict(connector.get("mapping_profile") or {})
    col_mapping = mapping_profile.get("columns") if isinstance(mapping_profile.get("columns"), dict) else None
    normalized = _normalize_assay_long_rows(dataset, col_mapping, connector_id, panel_id)
    if not normalized:
        return 0, None
    return len(normalized), compute_normalized_fingerprint(normalized, target_type="matching_assays")


def _ensure_remote_sheet(
    db: Any,
    sheet_name: str,
    *,
    min_rows: int,
    min_cols: int,
    reuse_empty_default: bool = False,
) -> None:
    sheets = db.list_sheets_live()
    titles = {str(s.get("title") or "").strip() for s in sheets}
    if sheet_name in titles:
        return

    if reuse_empty_default:
        for sheet_meta in sheets:
            sole_title = str(sheet_meta.get("title") or "").strip()
            if sole_title.lower() in _EMPTY_DEFAULT_SHEET_TITLES:
                live = db.read_sheet_live(sole_title, max_rows=5, max_cols=10)
                if int(live.get("non_empty_rows") or 0) == 0:
                    ren_res = db.rename_sheet(sole_title, sheet_name)
                    if not ren_res.ok:
                        raise RuntimeError(ren_res.error or f"重命名默认工作表为「{sheet_name}」失败")
                    return

    create_res = db.create_sheet(
        sheet_name,
        row_count=max(100, min_rows),
        col_count=max(20, min_cols),
    )
    if not create_res.ok:
        raise RuntimeError(create_res.error or f"在远端文档创建工作表「{sheet_name}」失败")


_SUMMARY_DATE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?|T\d{1,2}:\d{2}(?::\d{2})?)?$")
_MAX_DYNAMIC_READ_ROWS = 25000
_MAX_DYNAMIC_READ_COLS = 2000


def _strip_leading_formula_quote(text: str) -> str:
    if len(text) >= 2 and text[0] == "'" and text[1] in ("+", "-", "="):
        return text[1:]
    return text


def _compute_live_read_bounds(
    sheet_meta: Optional[Mapping[str, Any]],
    *,
    target_rows: int,
    target_cols: int,
) -> Tuple[int, int]:
    """结合目标尺寸与远端真实 sheet row_count/col_count 计算读取范围，防止旧尾列/深行被默认值截断。"""
    meta_rows = int((sheet_meta or {}).get("row_count") or 0)
    meta_cols = int((sheet_meta or {}).get("col_count") or 0)
    req_rows = min(
        _MAX_DYNAMIC_READ_ROWS,
        max(1000, int(target_rows) + 200, meta_rows + 20),
    )
    req_cols = min(
        _MAX_DYNAMIC_READ_COLS,
        max(40, int(target_cols) + 10, meta_cols + 4),
    )
    return req_rows, req_cols


def _read_sheet_live_complete(
    db: Any,
    sheet_name: str,
    *,
    target_rows: int,
    target_cols: int,
    sheet_meta: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """读取远端工作表完整网格；若回报 truncated 且实际行数仍在安全阈值内，按真实行数放大重读一次。"""
    req_rows, req_cols = _compute_live_read_bounds(
        sheet_meta,
        target_rows=target_rows,
        target_cols=target_cols,
    )
    live = db.read_sheet_live(sheet_name, max_rows=req_rows, max_cols=req_cols)
    actual_rows = int(live.get("sheet_row_count") or 0)
    actual_cols = int(live.get("sheet_col_count") or 0)
    need_expand_rows = bool(live.get("truncated")) and actual_rows > req_rows and req_rows < _MAX_DYNAMIC_READ_ROWS
    need_expand_cols = actual_cols > req_cols and req_cols < _MAX_DYNAMIC_READ_COLS
    if need_expand_rows or need_expand_cols:
        next_rows = min(_MAX_DYNAMIC_READ_ROWS, max(req_rows, actual_rows + 50))
        next_cols = min(_MAX_DYNAMIC_READ_COLS, max(req_cols, actual_cols + 4))
        live = db.read_sheet_live(sheet_name, max_rows=next_rows, max_cols=next_cols)
    return live


def _cell_display_values_equal(new_text: Any, old_text: str) -> bool:
    """比较新旧单元格值，兼容腾讯文档日期斜杠改写及纯文本前导单引号转义符。"""
    new_str = "" if new_text is None else str(new_text)
    if new_str == old_text:
        return True
    if _strip_leading_formula_quote(new_str) == _strip_leading_formula_quote(old_text):
        return True
    if _SUMMARY_DATE_RE.fullmatch(new_str.strip()) and _SUMMARY_DATE_RE.fullmatch(old_text.strip()):
        norm_new = normalize_assay_date(new_str)
        norm_old = normalize_assay_date(old_text)
        if norm_new and norm_old and norm_new == norm_old:
            return True
    return False


def _sync_sheet_grid_diff(
    db: Any,
    sheet_name: str,
    headers: List[str],
    rows: List[List[str]],
    *,
    freeze_rows: int = 1,
    freeze_cols: int = 0,
    prefetched_live: Optional[Dict[str, Any]] = None,
) -> Dict[str, int]:
    """逐格比对远端工作表与目标网格，仅下发变更单元格并清理旧多余尾行/列。"""
    grid = [headers, *rows]
    meta_list = [s for s in db.list_sheets_live() if s.get("title") == sheet_name]
    sheet_meta = meta_list[0] if meta_list else None
    target_col_width = max((len(r) for r in grid), default=len(headers))
    live = (
        prefetched_live
        if prefetched_live is not None
        else _read_sheet_live_complete(
            db,
            sheet_name,
            target_rows=len(grid),
            target_cols=target_col_width,
            sheet_meta=sheet_meta,
        )
    )
    if bool(live.get("truncated")):
        raise RemoteSheetWriteError(
            f"远端工作表「{sheet_name}」读取被截断（行={live.get('non_empty_rows')}/{live.get('sheet_row_count')}），"
            "已中止差异推送以防漏覆盖或重复写入。"
        )
    prev_rows = int(live.get("non_empty_rows") or 0)
    prev_cols = int(live.get("non_empty_cols") or 0)
    used_cols = max(prev_cols, int(live.get("used_cols") or 0))
    sheet_col_cap = max(used_cols, target_col_width)

    if sheet_meta:
        cur_col_cap = int(meta_list[0].get("col_count") or 0)
        if cur_col_cap > 0 and target_col_width > cur_col_cap and hasattr(db, "insert_cols"):
            ins_res = db.insert_cols(
                sheet_name,
                cur_col_cap - 1,
                target_col_width - cur_col_cap + 8,
                position="after",
            )
            if not ins_res.ok:
                raise RemoteSheetWriteError(ins_res.error or f"工作表「{sheet_name}」扩展列数失败")

    cleared_ranges = 0
    if prev_rows > len(grid):
        clr = db.clear_range(sheet_name, len(grid), prev_rows - 1, 0, max(0, sheet_col_cap - 1))
        if not clr.ok:
            raise RemoteSheetWriteError(clr.error or f"清理工作表「{sheet_name}」旧尾行失败")
        cleared_ranges += 1

    if prev_cols > len(headers) and grid:
        max_row_clear = max(prev_rows, len(grid)) - 1
        clr_cols = db.clear_range(sheet_name, 0, max_row_clear, len(headers), prev_cols - 1)
        if not clr_cols.ok:
            raise RemoteSheetWriteError(clr_cols.error or f"清理工作表「{sheet_name}」旧多余列失败")
        cleared_ranges += 1

    if used_cols > len(headers) and grid and hasattr(db, "delete_cols"):
        del_cols = db.delete_cols(sheet_name, len(headers), used_cols - len(headers))
        if not del_cols.ok:
            raise RemoteSheetWriteError(del_cols.error or f"移除工作表「{sheet_name}」多余尾部列失败")
        cleared_ranges += 1

    old_grid = live.get("formatted_grid") or live.get("raw_grid") or []
    diff_updates: List[CellUpdate] = []
    skipped_unchanged = 0
    for r_idx, row in enumerate(grid):
        old_row = old_grid[r_idx] if r_idx < len(old_grid) else []
        for c_idx, val in enumerate(row):
            new_text = "" if val is None else val
            old_raw = old_row[c_idx] if c_idx < len(old_row) else ""
            old_text = "" if old_raw is None else str(old_raw)
            if not _cell_display_values_equal(new_text, old_text):
                diff_updates.append(CellUpdate(row=r_idx, col=c_idx, value=new_text))
            else:
                skipped_unchanged += 1

    for start in range(0, len(diff_updates), _SYNC_CELL_BATCH_SIZE):
        batch = diff_updates[start : start + _SYNC_CELL_BATCH_SIZE]
        res = db.batch_set_cells(sheet_name, batch)
        if not res.ok:
            raw_err = str(res.error or "").strip()
            msg = (
                raw_err
                if sheet_name in raw_err
                else (f"写入远端工作表「{sheet_name}」失败: {raw_err}" if raw_err else f"写入远端工作表「{sheet_name}」失败")
            )
            logger.error(
                "配型同步写入远端工作表失败: sheet=%s, batch=%d..%d/%d, error=%s",
                sheet_name,
                start,
                start + len(batch),
                len(diff_updates),
                msg,
            )
            raise RemoteSheetWriteError(msg)

    if (diff_updates or cleared_ranges > 0 or prev_rows == 0) and hasattr(db, "set_freeze"):
        db.set_freeze(sheet_name, row_count=freeze_rows, col_count=freeze_cols)

    return {
        "updated_cells": len(diff_updates),
        "skipped_unchanged_cells": skipped_unchanged,
        "cleared_ranges": cleared_ranges,
    }


def _record_push_audit_and_connector_state(
    pipeline: Any,
    *,
    connector_id: str,
    panel_id: Optional[str],
    effective_sheet_id: str,
    tables: Dict[str, Any],
    fingerprint: str,
    removed_legacy_sheets: Optional[List[str]] = None,
) -> str:
    now_iso = datetime.now(timezone.utc).isoformat()
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    export_mode = str(tables.get("export_mode") or EXPORT_MODE_COMPACT_MATRIX)
    conn_row = pipeline.get_connector(connector_id)
    mapping_profile = dict(conn_row.get("mapping_profile") or {})
    is_scoped = bool(panel_id and str(panel_id).strip())
    has_global_scope = str(mapping_profile.get("scope_mode") or "").strip() == "global"
    if is_scoped:
        panel_fps = dict(mapping_profile.get("panel_fingerprints") or {})
        panel_fps[str(panel_id).strip()] = fingerprint
        mapping_profile["panel_fingerprints"] = panel_fps
        scoped_pid = str(panel_id).strip()
        mapping_profile["last_pushed_panel_id"] = scoped_pid
        panel_info = MatchingStore(db_path=pipeline.db_path).get_panel(scoped_pid)
        mapping_profile["last_pushed_panel_name"] = str((panel_info or {}).get("name") or scoped_pid).strip()
        if not has_global_scope:
            mapping_profile["layout_mode"] = (
                "wide_matrix" if export_mode == EXPORT_MODE_COMPACT_MATRIX else "long_table"
            )
            mapping_profile["sheet_id"] = effective_sheet_id
            mapping_profile["panel_id"] = scoped_pid
    else:
        mapping_profile["scope_mode"] = "global"
        mapping_profile["layout_mode"] = (
            "wide_matrix" if export_mode == EXPORT_MODE_COMPACT_MATRIX else "long_table"
        )
        mapping_profile["sheet_id"] = effective_sheet_id
        mapping_profile.pop("panel_id", None)
        mapping_profile.pop("last_pushed_panel_id", None)
        mapping_profile.pop("last_pushed_panel_name", None)

    groups_summary = [
        {
            "group_code": g["group_code"],
            "group_label": g["group_label"],
            "export_mode": export_mode,
            "detail_sheet_name": g["detail_sheet_name"],
            "matrix_sheet_name": g["matrix_sheet_name"],
            "summary_sheet_name": g["summary_sheet_name"],
            "assay_count": g["assay_count"],
            "summary_count": g["summary_count"],
            "matrix_phages": g["matrix_phages"],
            "matrix_hosts": g["matrix_hosts"],
        }
        for g in tables.get("groups", [])
    ]
    sheet_counts = {
        str(g["matrix_sheet_name"] if export_mode == EXPORT_MODE_COMPACT_MATRIX else g["detail_sheet_name"]): int(
            g["assay_count"]
        )
        for g in tables.get("groups", [])
    }
    summary = {
        "direction": "push_remote",
        "export_mode": export_mode,
        "split_by_species": bool(tables.get("split_by_species")),
        "detail_sheet_name": effective_sheet_id,
        "detail_sheet_names": [g["detail_sheet_name"] for g in tables.get("groups", [])],
        "matrix_sheet_names": [g["matrix_sheet_name"] for g in tables.get("groups", [])],
        "summary_sheet_names": [g["summary_sheet_name"] for g in tables.get("groups", [])],
        "groups": groups_summary,
        "sheet_counts": sheet_counts,
        "removed_legacy_sheets": list(removed_legacy_sheets or []),
        "pushed_assay_count": tables["assay_count"],
        "summary_count": tables.get("summary_count", 0),
        "matrix_phages": tables["matrix_phages"],
        "matrix_hosts": tables["matrix_hosts"],
        "fingerprint": fingerprint,
    }
    snap_headers = (
        tables["summary_headers"]
        if export_mode == EXPORT_MODE_COMPACT_MATRIX
        else tables["detail_headers"]
    )
    snap_rows = (
        tables["summary_rows"]
        if export_mode == EXPORT_MODE_COMPACT_MATRIX
        else tables["detail_rows"]
    )
    snap_norm = (
        tables.get("matrix_normalized_rows", tables["normalized_rows"])
        if export_mode == EXPORT_MODE_COMPACT_MATRIX
        else tables["normalized_rows"]
    )
    dataset = TabularDataset(
        headers=snap_headers,
        rows=snap_rows,
        source_label=effective_sheet_id,
    )
    snap_rel_path = pipeline._write_snapshot(  # noqa: SLF001
        connector_id,
        run_id,
        dataset,
        snap_norm,
        summary,
    )

    db_conn = pipeline._connect()  # noqa: SLF001
    try:
        db_conn.execute(
            """
            INSERT INTO biobank_sync_runs (
                id, connector_id, target_type, panel_id, status,
                total_rows, inserted_count, updated_count, conflict_count, skipped_count,
                snapshot_rel_path, diff_summary_json, error_message, started_at, finished_at
            )
            VALUES (?, ?, 'matching_assays', ?, 'completed', ?, 0, ?, 0, 0, ?, ?, NULL, ?, ?)
            """,
            (
                run_id,
                connector_id,
                panel_id,
                len(snap_rows),
                tables["assay_count"],
                snap_rel_path,
                json.dumps(summary, ensure_ascii=False),
                now_iso,
                now_iso,
            ),
        )
        if is_scoped and has_global_scope:
            # 局部面板推送到已有全库基线的连接器时，只刷新同步时间戳与面板指纹，不动全库基线指针
            db_conn.execute(
                """
                UPDATE biobank_connectors
                SET mapping_profile_json = ?,
                    last_sync_status = 'completed',
                    last_sync_at = ?,
                    last_checked_at = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(mapping_profile, ensure_ascii=False),
                    now_iso,
                    now_iso,
                    datetime.now().isoformat(),
                    connector_id,
                ),
            )
            db_conn.execute(
                "UPDATE phage_host_assays SET synced_at = ? WHERE panel_id = ?",
                (now_iso, str(panel_id).strip()),
            )
        else:
            if is_scoped:
                db_conn.execute(
                    "UPDATE phage_host_assays SET synced_at = ? WHERE panel_id = ?",
                    (now_iso, str(panel_id).strip()),
                )
            else:
                db_conn.execute("UPDATE phage_host_assays SET synced_at = ?", (now_iso,))
            db_conn.execute(
                """
                UPDATE biobank_connectors
                SET target_type = 'matching_assays',
                    mapping_profile_json = ?,
                    auto_sync_sheet_id = ?,
                    last_sync_status = 'completed',
                    last_sync_at = ?,
                    last_checked_at = ?,
                    last_fingerprint = ?,
                    last_change_status = 'synced',
                    last_changed_at = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(mapping_profile, ensure_ascii=False),
                    effective_sheet_id,
                    now_iso,
                    now_iso,
                    fingerprint,
                    now_iso,
                    datetime.now().isoformat(),
                    connector_id,
                ),
            )
        db_conn.commit()
    finally:
        db_conn.close()
    return run_id


def _record_push_failure_audit(
    pipeline: Any,
    *,
    connector_id: str,
    panel_id: Optional[str],
    effective_sheet_id: str,
    tables: Mapping[str, Any],
    error_message: str,
    error_code: str,
) -> str:
    """推送后置保存确认或回读核验失败时记录 failed 审计并保留原指纹，绝不将残缺远端标记为完成。"""
    now_iso = datetime.now(timezone.utc).isoformat()
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    summary = {
        "direction": "push_remote",
        "export_mode": str(tables.get("export_mode") or EXPORT_MODE_COMPACT_MATRIX),
        "detail_sheet_name": effective_sheet_id,
        "error_code": error_code,
        "error": error_message,
        "pushed_assay_count": int(tables.get("assay_count") or 0),
    }
    db_conn = pipeline._connect()  # noqa: SLF001
    try:
        db_conn.execute(
            """
            INSERT INTO biobank_sync_runs (
                id, connector_id, target_type, panel_id, status,
                total_rows, inserted_count, updated_count, conflict_count, skipped_count,
                snapshot_rel_path, diff_summary_json, error_message, started_at, finished_at
            )
            VALUES (?, ?, 'matching_assays', ?, 'failed', ?, 0, 0, 0, 0, NULL, ?, ?, ?, ?)
            """,
            (
                run_id,
                connector_id,
                panel_id,
                int(tables.get("assay_count") or 0),
                json.dumps(summary, ensure_ascii=False),
                error_message,
                now_iso,
                now_iso,
            ),
        )
        db_conn.execute(
            """
            UPDATE biobank_connectors
            SET last_error = ?, updated_at = ?
            WHERE id = ?
            """,
            (error_message, datetime.now().isoformat(), connector_id),
        )
        db_conn.commit()
    finally:
        db_conn.close()
    return run_id


def _build_allowed_matching_sheets(
    tables: Mapping[str, Any],
    clean_detail: str,
    clean_matrix: str,
    genus_index: Mapping[str, Any],
    *,
    clean_summary: str = MATCHING_SUMMARY_SHEET_NAME,
) -> set[str]:
    allowed: set[str] = {
        clean_detail,
        clean_matrix,
        clean_summary,
        MATCHING_DETAIL_SHEET_NAME,
        MATCHING_MATRIX_SHEET_NAME,
        MATCHING_SUMMARY_SHEET_NAME,
        "Sheet1",
        "sheet1",
        "工作表1",
        "工作表 1",
    }
    for group in tables.get("groups", []):
        allowed.add(str(group["detail_sheet_name"]))
        allowed.add(str(group["matrix_sheet_name"]))
        allowed.add(str(group["summary_sheet_name"]))
    for prefix, _label in genus_index["bacteria_code_to_meta"].values():
        d_name, m_name = format_species_sheet_names(prefix)
        s_name = format_species_summary_sheet_name(prefix)
        allowed.add(d_name)
        allowed.add(m_name)
        allowed.add(s_name)
    d_un, m_un = format_species_sheet_names("未分类")
    allowed.add(d_un)
    allowed.add(m_un)
    allowed.add(format_species_summary_sheet_name("未分类"))
    return allowed


def _is_candidate_remote_detail_sheet(title: str) -> bool:
    clean = (title or "").strip()
    if not clean:
        return False
    if is_summary_sheet_title(clean) or is_matching_summary_sheet_title(clean) or is_matching_matrix_sheet_title(clean):
        return False
    return clean.lower() not in _EMPTY_DEFAULT_SHEET_TITLES


def _is_candidate_remote_matching_sheet(title: str) -> bool:
    clean = (title or "").strip()
    if not clean:
        return False
    if clean.lower() in _EMPTY_DEFAULT_SHEET_TITLES or is_summary_sheet_title(clean):
        return False
    return True


def _collect_remote_snapshots(
    db: Any,
    connector_id: str,
    connector: Mapping[str, Any],
    *,
    panel_id: Optional[str],
    existing_titles: Sequence[str],
    candidate_max_rows: int,
    candidate_max_cols: int,
    sheet_meta_by_title: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Tuple[Dict[str, Dict[str, Any]], List[str], List[Dict[str, Any]], List[str], List[Dict[str, Any]]]:
    """统一单次预读远端工作表快照，分别提取明细表组与矩阵表组规范化行供冲突校验及差量写入复用。"""
    from .sync_pipeline import (
        _assign_dated_external_row_keys,
        _normalize_assay_long_rows,
        _normalize_matching_matrix_datasets,
    )

    prefetched: Dict[str, Dict[str, Any]] = {}
    detail_titles: List[str] = []
    detail_normalized: List[Dict[str, Any]] = []
    matrix_titles: List[str] = []
    matrix_sheets_info: List[Dict[str, Any]] = []

    mapping_profile = dict(connector.get("mapping_profile") or {})
    col_mapping = mapping_profile.get("columns") if isinstance(mapping_profile.get("columns"), dict) else None

    for title in existing_titles:
        if not _is_candidate_remote_matching_sheet(title):
            continue
        live = _read_sheet_live_complete(
            db,
            title,
            target_rows=candidate_max_rows,
            target_cols=candidate_max_cols,
            sheet_meta=(sheet_meta_by_title or {}).get(title),
        )
        if bool(live.get("truncated")):
            raise RemoteSheetWriteError(
                f"预检远端工作表「{title}」时读取被截断（已读 {live.get('non_empty_rows')}/{live.get('sheet_row_count')} 行），"
                "为防冲突误判与不完整覆写已中止操作，请确认表格懒加载稳定后重试。"
            )
        prefetched[title] = live
        headers = [str(h or "") for h in (live.get("headers") or [])]
        fmt_grid = live.get("formatted_grid") or live.get("raw_grid") or []
        rows = [list(r) for r in fmt_grid[1:]] if len(fmt_grid) > 1 else []
        if is_matching_summary_sheet_title(title):
            continue
        if is_matching_matrix_grid(title, headers):
            matrix_titles.append(title)
            if rows:
                matrix_sheets_info.append({"title": title, "headers": headers, "rows": rows})
            continue
        if is_matching_detail_sheet(title, headers):
            detail_titles.append(title)
            if rows:
                dataset = TabularDataset(headers=headers, rows=rows, source_label=title)
                detail_normalized.extend(_normalize_assay_long_rows(dataset, col_mapping, connector_id, panel_id))

    _assign_dated_external_row_keys(detail_normalized)
    matrix_normalized, _counts, _unparsed = (
        _normalize_matching_matrix_datasets(
            matrix_sheets_info,
            col_mapping,
            panel_id or connector_id,
            panel_id,
        )
        if matrix_sheets_info
        else ([], {}, 0)
    )
    return prefetched, detail_titles, detail_normalized, matrix_titles, matrix_normalized


def _check_remote_conflict_multi(
    db: Any,
    connector_id: str,
    connector: Mapping[str, Any],
    *,
    panel_id: Optional[str],
    tables: Mapping[str, Any],
    existing_titles: Sequence[str],
    max_rows: int,
    max_cols: int,
    local_panel_name: str = "",
    sheet_meta_by_title: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    prefetched, detail_titles, detail_normalized, matrix_titles, matrix_normalized = _collect_remote_snapshots(
        db,
        connector_id,
        connector,
        panel_id=panel_id,
        existing_titles=existing_titles,
        candidate_max_rows=max_rows,
        candidate_max_cols=max_cols,
        sheet_meta_by_title=sheet_meta_by_title,
    )
    local_row_count = int(tables.get("assay_count") or 0)
    has_summary_sheets = any(is_matching_summary_sheet_title(t) for t in existing_titles)
    use_matrix_baseline = bool(matrix_titles) and (has_summary_sheets or not detail_titles)
    active_normalized = matrix_normalized if use_matrix_baseline else detail_normalized
    active_titles = matrix_titles if use_matrix_baseline else detail_titles
    local_fingerprint = str(
        tables.get("matrix_fingerprint")
        if use_matrix_baseline
        else tables.get("detail_fingerprint") or ""
    )

    remote_count = len(active_normalized)
    if remote_count == 0:
        return None, prefetched

    sheet_label = "、".join(active_titles) if active_titles else MATCHING_MATRIX_SHEET_NAME
    target_panel = (local_panel_name or "").strip()
    mapping_profile = dict(connector.get("mapping_profile") or {})
    scoped_panel = str(panel_id or "").strip()

    if scoped_panel:
        other_panels: Dict[str, int] = {}
        if detail_normalized and target_panel:
            for row in detail_normalized:
                ref_panel = str(row.get("panel_name") or "").strip()
                if ref_panel and ref_panel != target_panel:
                    other_panels[ref_panel] = other_panels.get(ref_panel, 0) + 1
        last_pushed_panel = str(mapping_profile.get("last_pushed_panel_id") or "").strip()
        if not other_panels and last_pushed_panel and last_pushed_panel != scoped_panel:
            last_panel_label = str(mapping_profile.get("last_pushed_panel_name") or "").strip() or f"面板:{last_pushed_panel}"
            other_panels[last_panel_label] = remote_count

        if other_panels:
            other_count = sum(other_panels.values())
            names = "、".join(list(other_panels.keys())[:5])
            return (
                {
                    "ok": False,
                    "verified": False,
                    "conflict": True,
                    "error_code": "remote_conflict",
                    "conflict_scope": "other_panel",
                    "connector_id": connector_id,
                    "detail_sheet_name": sheet_label,
                    "detail_sheet_names": active_titles,
                    "remote_row_count": remote_count,
                    "local_row_count": local_row_count,
                    "other_panel_count": other_count,
                    "other_panel_names": list(other_panels.keys())[:20],
                    "message": (
                        f"远端「{sheet_label}」中还有其它实验的数据（{other_count} 条，涉及：{names}）。"
                        f"本次推送会用「{target_panel or scoped_panel}」的数据重写整张表并覆盖这些行，请先确认。"
                    ),
                },
                prefetched,
            )

    remote_fp = compute_normalized_fingerprint(active_normalized, target_type="matching_assays")
    if scoped_panel:
        panel_fps = mapping_profile.get("panel_fingerprints")
        baseline_fp = (
            str(panel_fps.get(scoped_panel) or "").strip()
            if isinstance(panel_fps, Mapping)
            else ""
        )
    else:
        baseline_fp = str(connector.get("last_fingerprint") or "").strip()
    if remote_fp != local_fingerprint and (not baseline_fp or remote_fp != baseline_fp):
        local_norm_rows = (
            tables.get("matrix_normalized_rows")
            if use_matrix_baseline
            else tables.get("normalized_rows")
        ) or []
        diff_detail = build_matching_conflict_samples(active_normalized, local_norm_rows, limit=15)
        diff_parts: List[str] = []
        if diff_detail["value_diff_count"]:
            diff_parts.append(f"读数分歧 {diff_detail['value_diff_count']} 对")
        if diff_detail["remote_only_count"]:
            diff_parts.append(f"远端独有 {diff_detail['remote_only_count']} 对")
        if diff_detail["local_only_count"]:
            diff_parts.append(f"本地独有 {diff_detail['local_only_count']} 对")
        diff_suffix = f"（{'，'.join(diff_parts)}）" if diff_parts else ""
        return (
            {
                "ok": False,
                "verified": False,
                "conflict": True,
                "error_code": "remote_conflict",
                "conflict_scope": "remote_newer",
                "connector_id": connector_id,
                "detail_sheet_name": sheet_label,
                "detail_sheet_names": active_titles,
                "remote_row_count": remote_count,
                "local_row_count": local_row_count,
                "remote_fingerprint": remote_fp,
                "baseline_fingerprint": baseline_fp or None,
                "local_fingerprint": local_fingerprint,
                "remote_only_count": diff_detail["remote_only_count"],
                "local_only_count": diff_detail["local_only_count"],
                "value_diff_count": diff_detail["value_diff_count"],
                "conflict_samples": diff_detail["conflict_samples"],
                "message": (
                    f"检测到远端「{sheet_label}」包含本地尚未同步的变更"
                    f"（远端 {remote_count} 条，本地 {local_row_count} 条）{diff_suffix}。"
                    "为防误覆盖，已拦截本次推送，请先拉取同步后再推送或确认强制覆盖。"
                ),
            },
            prefetched,
        )
    return None, prefetched


def _is_stale_managed_sheet(
    title: str,
    *,
    target_titles: set[str],
    allowed_titles: set[str],
    prefetched: Mapping[str, Dict[str, Any]],
) -> bool:
    if title in target_titles:
        return False
    if title in {MATCHING_DETAIL_SHEET_NAME, MATCHING_MATRIX_SHEET_NAME, MATCHING_SUMMARY_SHEET_NAME}:
        return True
    if title not in allowed_titles:
        return False
    if title.endswith(MATCHING_MATRIX_SUFFIX) or title.endswith(MATCHING_SUMMARY_SUFFIX):
        return True
    if title.endswith(MATCHING_DETAIL_SUFFIX):
        live = prefetched.get(title)
        if live is None:
            return True
        headers = [str(h or "") for h in (live.get("headers") or [])]
        return not headers or is_matching_detail_sheet(title, headers)
    return False


def _cleanup_stale_matching_sheets(
    db: Any,
    *,
    target_titles: set[str],
    allowed_titles: set[str],
    prefetched: Mapping[str, Dict[str, Any]],
) -> List[str]:
    removed: List[str] = []
    live_sheets = list(db.list_sheets_live())
    remaining_count = len(live_sheets)

    for meta in live_sheets:
        title = str(meta.get("title") or "").strip()
        if not title or not _is_stale_managed_sheet(
            title,
            target_titles=target_titles,
            allowed_titles=allowed_titles,
            prefetched=prefetched,
        ):
            continue
        deleted_ok = False
        if remaining_count > 1 and hasattr(db, "delete_sheet"):
            try:
                res = db.delete_sheet(title)
                if res.ok:
                    deleted_ok = True
                    remaining_count -= 1
            except Exception as exc:
                logger.warning("删除废弃配型工作表「%s」失败，将尝试清空数据: %s", title, exc)
        if deleted_ok:
            removed.append(title)
            continue
        if hasattr(db, "clear_range"):
            live = prefetched.get(title) or db.read_sheet_live(title, max_rows=2000, max_cols=40)
            n_rows = int(live.get("non_empty_rows") or 0)
            n_cols = int(live.get("non_empty_cols") or 0)
            if n_rows > 0 and n_cols > 0:
                clr = db.clear_range(title, 0, n_rows - 1, 0, n_cols - 1)
                if clr.ok:
                    removed.append(title)
    return removed


def _push_local_workbook(
    pipeline: Any,
    connector_id: str,
    config: Mapping[str, Any],
    *,
    panel_id: Optional[str],
    effective_sheet_id: str,
    split_by_species: bool,
    sync_matrix_sheet: bool,
    export_mode: str,
    include_negatives: bool,
    tables: Dict[str, Any],
    fingerprint: str,
) -> Dict[str, Any]:
    raw_path = str(config.get("path") or "").strip()
    if not raw_path:
        raise ValueError("本地文件连接器缺少 path 配置")
    target = Path(raw_path).expanduser().resolve()
    if target.is_dir():
        target = target / "biobank_matching_sync.xlsx"
    target.parent.mkdir(parents=True, exist_ok=True)
    xlsx_bytes = build_matching_workbook_xlsx_bytes(
        pipeline.db_path,
        panel_id=panel_id,
        include_existing_data=True,
        split_by_species=split_by_species,
        export_mode=export_mode,
        include_negatives=include_negatives,
    )
    target.write_bytes(xlsx_bytes)
    run_id = _record_push_audit_and_connector_state(
        pipeline,
        connector_id=connector_id,
        panel_id=panel_id,
        effective_sheet_id=effective_sheet_id,
        tables=tables,
        fingerprint=fingerprint,
    )
    detail_names = (
        [str(g["detail_sheet_name"]) for g in tables["groups"]]
        if export_mode == EXPORT_MODE_ARCHIVE_FULL
        else []
    )
    summary_names = [str(g["summary_sheet_name"]) for g in tables["groups"]]
    matrix_names = [str(g["matrix_sheet_name"]) for g in tables["groups"]] if sync_matrix_sheet else []
    if export_mode == EXPORT_MODE_COMPACT_MATRIX:
        total_cells = sum(
            sum(len(r) for r in g["matrix_rows"])
            + len(g["matrix_headers"])
            + sum(len(r) for r in g["summary_rows"])
            + len(g["summary_headers"])
            for g in tables["groups"]
        )
    else:
        total_cells = sum(len(row) for row in tables["detail_rows"]) + len(tables["detail_headers"]) * max(
            1, len(tables["groups"])
        )
    return {
        "ok": True,
        "verified": True,
        "conflict": False,
        "connector_id": connector_id,
        "run_id": run_id,
        "export_mode": export_mode,
        "split_by_species": split_by_species,
        "detail_sheet_name": effective_sheet_id,
        "matrix_sheet_name": matrix_names[0] if matrix_names else None,
        "detail_sheet_names": detail_names or summary_names,
        "summary_sheet_names": summary_names,
        "matrix_sheet_names": matrix_names,
        "sheet_groups": [
            {
                "group_code": g["group_code"],
                "group_label": g["group_label"],
                "detail_sheet_name": g["detail_sheet_name"],
                "summary_sheet_name": g["summary_sheet_name"],
                "matrix_sheet_name": g["matrix_sheet_name"] if sync_matrix_sheet else None,
                "assay_count": g["assay_count"],
                "summary_count": g["summary_count"],
            }
            for g in tables["groups"]
        ],
        "removed_legacy_sheets": [],
        "pushed_assay_count": tables["assay_count"],
        "summary_count": tables.get("summary_count", 0),
        "matrix_phages": tables["matrix_phages"],
        "matrix_hosts": tables["matrix_hosts"],
        "updated_cells": total_cells,
        "detail_updated_cells": total_cells,
        "matrix_updated_cells": 0,
        "skipped_unchanged_cells": 0,
        "cleared_ranges": 0,
        "force_overwritten": False,
        "fingerprint": fingerprint,
        "message": f"已写出 {tables['assay_count']} 条配型记录（{len(tables['groups'])} 个种属分表）至本地工作簿「{target.name}」。",
    }


def _build_remote_push_summary_message(
    assay_count: int,
    group_count: int,
    updated_cells: int,
    skipped_unchanged: int,
    cleared_ranges: int,
    removed_count: int,
) -> str:
    group_hint = f"（共 {group_count} 个种属分表）" if group_count > 0 else ""
    if updated_cells == 0 and cleared_ranges == 0 and removed_count == 0:
        return f"在线表格与本地 {assay_count} 条配型{group_hint}完全一致（跳过 {skipped_unchanged} 个未变更单元格）。"
    extra_parts: List[str] = []
    if cleared_ranges > 0:
        extra_parts.append(f"清理 {cleared_ranges} 处旧区域")
    if removed_count > 0:
        extra_parts.append(f"移除 {removed_count} 张旧表")
    if not extra_parts:
        return f"已同步 {assay_count} 条配型{group_hint}：增量写入 {updated_cells} 个变更单元格（跳过 {skipped_unchanged} 格）。"
    return f"已同步 {assay_count} 条配型{group_hint}：增量写入 {updated_cells} 格，{'、'.join(extra_parts)}。"


def _sync_single_remote_sheet(
    db: Any,
    sheet_name: str,
    headers: List[str],
    rows: List[List[str]],
    *,
    prefetched: Mapping[str, Dict[str, Any]],
    freeze_cols: int,
    min_rows_pad: int,
    min_cols_pad: int,
    reuse_empty_default: bool,
) -> Tuple[Dict[str, int], bool]:
    existed_before = sheet_name in prefetched
    _ensure_remote_sheet(
        db,
        sheet_name,
        min_rows=len(rows) + min_rows_pad,
        min_cols=len(headers) + min_cols_pad,
        reuse_empty_default=reuse_empty_default and not existed_before,
    )
    stats = _sync_sheet_grid_diff(
        db,
        sheet_name,
        headers,
        rows,
        freeze_rows=1,
        freeze_cols=freeze_cols,
        prefetched_live=prefetched.get(sheet_name),
    )
    mutated = stats["updated_cells"] > 0 or stats["cleared_ranges"] > 0 or not existed_before
    return stats, mutated


def _verify_single_sheet_content(
    sheet_title: str,
    live_back: Mapping[str, Any],
    expected_headers: Sequence[str],
    expected_rows: Sequence[Sequence[str]],
) -> bool:
    """对写后回读的工作表执行截断防护、行列边界及逐格显示值比对，防止虚假通过。"""
    if bool(live_back.get("truncated")):
        logger.warning("配型远端回读校验失败：工作表「%s」读取被截断。", sheet_title)
        return False
    actual_headers = list(live_back.get("headers") or [])
    if actual_headers[: len(expected_headers)] != list(expected_headers):
        logger.warning("配型远端回读校验失败：工作表「%s」首行表头不一致。", sheet_title)
        return False
    if any(str(cell or "").strip() != "" for cell in actual_headers[len(expected_headers) :]):
        logger.warning("配型远端回读校验失败：工作表「%s」表头存在多余尾列。", sheet_title)
        return False
    if int(live_back.get("non_empty_rows") or 0) != len(expected_rows) + 1:
        logger.warning(
            "配型远端回读校验失败：工作表「%s」有效行数不符 (actual=%s, expected=%d)。",
            sheet_title,
            live_back.get("non_empty_rows"),
            len(expected_rows) + 1,
        )
        return False
    if int(live_back.get("non_empty_cols") or 0) > len(expected_headers) or int(
        live_back.get("used_cols") or 0
    ) > len(expected_headers):
        logger.warning("配型远端回读校验失败：工作表「%s」超出预期列宽，疑似尾列未清理。", sheet_title)
        return False

    actual_grid = live_back.get("formatted_grid") or live_back.get("raw_grid") or []
    expected_grid = [list(expected_headers), *[list(r) for r in expected_rows]]
    if len(actual_grid) < len(expected_grid):
        logger.warning("配型远端回读校验失败：工作表「%s」回读网格行数不足。", sheet_title)
        return False

    for r_idx, exp_row in enumerate(expected_grid):
        act_row = actual_grid[r_idx]
        for c_idx, exp_val in enumerate(exp_row):
            act_raw = act_row[c_idx] if c_idx < len(act_row) else ""
            act_text = "" if act_raw is None else str(act_raw)
            if not _cell_display_values_equal(exp_val, act_text):
                logger.warning(
                    "配型远端回读校验失败：工作表「%s」第 %d 行第 %d 列内容不匹配 (expected=%r, actual=%r)。",
                    sheet_title,
                    r_idx + 1,
                    c_idx + 1,
                    exp_val,
                    act_text,
                )
                return False
        if any(str(cell or "").strip() != "" for cell in act_row[len(exp_row) :]):
            logger.warning("配型远端回读校验失败：工作表「%s」第 %d 行右侧存在残留单元格。", sheet_title, r_idx + 1)
            return False

    for tail_idx in range(len(expected_grid), len(actual_grid)):
        if any(str(cell or "").strip() != "" for cell in actual_grid[tail_idx]):
            logger.warning("配型远端回读校验失败：工作表「%s」第 %d 行存在未清理尾行。", sheet_title, tail_idx + 1)
            return False
    return True


def _verify_pushed_groups(
    db: Any,
    groups: Sequence[Mapping[str, Any]],
    *,
    prefetched: Mapping[str, Dict[str, Any]],
    changed_sheets: set[str],
    export_mode: str,
    sync_matrix_sheet: bool,
    removed_legacy_sheets: Sequence[str] = (),
    sheet_meta_by_title: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> bool:
    live_sheets = list(db.list_sheets_live())
    live_meta_map = {
        str(s.get("title") or "").strip(): s
        for s in live_sheets
        if str(s.get("title") or "").strip()
    }
    if sheet_meta_by_title:
        for title, meta in sheet_meta_by_title.items():
            if title in live_meta_map:
                merged = dict(meta)
                merged.update(live_meta_map[title])
                live_meta_map[title] = merged

    if removed_legacy_sheets:
        live_titles = set(live_meta_map.keys())
        for old_title in removed_legacy_sheets:
            if old_title in live_titles:
                old_live = _read_sheet_live_complete(
                    db,
                    old_title,
                    target_rows=5,
                    target_cols=10,
                    sheet_meta=live_meta_map.get(old_title),
                )
                if int(old_live.get("non_empty_rows") or 0) > 0:
                    return False

    targets_to_verify: List[Tuple[str, List[str], List[List[str]]]] = []
    for group in groups:
        if export_mode == EXPORT_MODE_COMPACT_MATRIX:
            if sync_matrix_sheet:
                targets_to_verify.append(
                    (str(group["matrix_sheet_name"]), list(group["matrix_headers"]), list(group["matrix_rows"]))
                )
            targets_to_verify.append(
                (str(group["summary_sheet_name"]), list(group["summary_headers"]), list(group["summary_rows"]))
            )
        else:
            targets_to_verify.append(
                (str(group["detail_sheet_name"]), list(group["detail_headers"]), list(group["detail_rows"]))
            )

    for sheet_title, expected_headers, expected_rows in targets_to_verify:
        live_back = (
            prefetched[sheet_title]
            if sheet_title not in changed_sheets and sheet_title in prefetched
            else _read_sheet_live_complete(
                db,
                sheet_title,
                target_rows=len(expected_rows) + 5,
                target_cols=len(expected_headers) + 10,
                sheet_meta=live_meta_map.get(sheet_title),
            )
        )
        if not _verify_single_sheet_content(sheet_title, live_back, expected_headers, expected_rows):
            return False
    return True


def _sync_remote_groups_and_verify(
    db: Any,
    *,
    groups: Sequence[Mapping[str, Any]],
    prefetched: Mapping[str, Dict[str, Any]],
    sync_matrix_sheet: bool,
    split_by_species: bool,
    export_mode: str = EXPORT_MODE_COMPACT_MATRIX,
    allow_stale_cleanup: bool = True,
    allowed_titles: set[str],
    verify_after_write: bool,
    sheet_meta_by_title: Optional[Mapping[str, Mapping[str, Any]]] = None,
    out_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, int], Dict[str, int], List[str], bool]:
    detail_totals = {"updated_cells": 0, "skipped_unchanged_cells": 0, "cleared_ranges": 0}
    matrix_totals = {"updated_cells": 0, "skipped_unchanged_cells": 0, "cleared_ranges": 0}
    changed_sheets: set[str] = set()
    target_titles: set[str] = set()

    if hasattr(db, "mark_pre_mutation_state"):
        db.mark_pre_mutation_state()

    for idx, group in enumerate(groups):
        m_title = str(group["matrix_sheet_name"])
        m_headers = list(group["matrix_headers"])
        m_rows = list(group["matrix_rows"])

        if export_mode == EXPORT_MODE_COMPACT_MATRIX:
            if sync_matrix_sheet:
                target_titles.add(m_title)
                m_stats, m_mut = _sync_single_remote_sheet(
                    db,
                    m_title,
                    m_headers,
                    m_rows,
                    prefetched=prefetched,
                    freeze_cols=1,
                    min_rows_pad=30,
                    min_cols_pad=8,
                    reuse_empty_default=(idx == 0),
                )
                for k in matrix_totals:
                    matrix_totals[k] += m_stats[k]
                if m_mut:
                    changed_sheets.add(m_title)

            s_title = str(group["summary_sheet_name"])
            s_headers = list(group["summary_headers"])
            s_rows = list(group["summary_rows"])
            target_titles.add(s_title)
            s_stats, s_mut = _sync_single_remote_sheet(
                db,
                s_title,
                s_headers,
                s_rows,
                prefetched=prefetched,
                freeze_cols=0,
                min_rows_pad=40,
                min_cols_pad=4,
                reuse_empty_default=(idx == 0 and not sync_matrix_sheet),
            )
            for k in detail_totals:
                detail_totals[k] += s_stats[k]
            if s_mut:
                changed_sheets.add(s_title)
            continue

        d_title = str(group["detail_sheet_name"])
        d_headers = list(group["detail_headers"])
        d_rows = list(group["detail_rows"])
        target_titles.add(d_title)
        d_stats, d_mut = _sync_single_remote_sheet(
            db,
            d_title,
            d_headers,
            d_rows,
            prefetched=prefetched,
            freeze_cols=0,
            min_rows_pad=60,
            min_cols_pad=4,
            reuse_empty_default=(idx == 0),
        )
        for k in detail_totals:
            detail_totals[k] += d_stats[k]
        if d_mut:
            changed_sheets.add(d_title)

        if sync_matrix_sheet:
            target_titles.add(m_title)
            m_stats, m_mut = _sync_single_remote_sheet(
                db,
                m_title,
                m_headers,
                m_rows,
                prefetched=prefetched,
                freeze_cols=1,
                min_rows_pad=30,
                min_cols_pad=8,
                reuse_empty_default=False,
            )
            for k in matrix_totals:
                matrix_totals[k] += m_stats[k]
            if m_mut:
                changed_sheets.add(m_title)

    removed_sheets: List[str] = []
    if split_by_species and allow_stale_cleanup:
        removed_sheets = _cleanup_stale_matching_sheets(
            db,
            target_titles=target_titles,
            allowed_titles=allowed_titles,
            prefetched=prefetched,
        )

    total_mutated = (
        detail_totals["updated_cells"]
        + matrix_totals["updated_cells"]
        + detail_totals["cleared_ranges"]
        + matrix_totals["cleared_ranges"]
        + len(removed_sheets)
    )
    logger.info(
        "配型远端差量下发完成: target_sheets=%s, detail_updated=%d, matrix_updated=%d, cleared=%d, skipped_unchanged=%d",
        sorted(target_titles),
        detail_totals["updated_cells"],
        matrix_totals["updated_cells"],
        detail_totals["cleared_ranges"] + matrix_totals["cleared_ranges"],
        detail_totals["skipped_unchanged_cells"] + matrix_totals["skipped_unchanged_cells"],
    )
    save_error = ""
    if total_mutated > 0 and hasattr(db, "wait_until_saved"):
        # 大批量写入时腾讯文档落盘可能明显慢于小批量，且页面上报状态存在延迟。
        save_timeout = max(40.0, min(120.0, 25.0 + float(total_mutated) / 40.0))
        save_res = db.wait_until_saved(timeout_sec=save_timeout)
        logger.info("配型推送等待远端保存结果: mutated=%d, save_res=%s", total_mutated, save_res)
        if isinstance(save_res, Mapping) and (
            save_res.get("network_error") or save_res.get("saved") is False
        ):
            tip = str(save_res.get("status_text") or "").strip()
            save_error = f"在线表格保存状态未确认落盘（{tip}）" if tip else "在线表格保存状态超时或网络断开，未能确认落盘"
            logger.error("配型推送保存确认失败: mutated=%d, detail=%s", total_mutated, save_res)

    verify_changed_sheets = set(changed_sheets)
    if verify_after_write and total_mutated > 0 and not save_error and hasattr(db, "reload_for_server_verification"):
        reload_ok = bool(db.reload_for_server_verification())
        if not reload_ok:
            save_error = "页面重载核验时检测到未落盘修改或重连异常，已拦截写入完成指纹，请重试推送。"
            logger.error("配型推送重载核验失败，疑似云端协同保存未收齐: mutated=%d", total_mutated)
        else:
            verify_changed_sheets = set(changed_sheets) | target_titles

    if out_meta is not None and save_error:
        out_meta["save_error"] = save_error

    verified = False
    if verify_after_write and not save_error:
        verified = _verify_pushed_groups(
            db,
            groups,
            prefetched=prefetched,
            changed_sheets=verify_changed_sheets,
            export_mode=export_mode,
            sync_matrix_sheet=sync_matrix_sheet,
            removed_legacy_sheets=removed_sheets,
            sheet_meta_by_title=sheet_meta_by_title,
        )

    return detail_totals, matrix_totals, removed_sheets, verified


def push_matching_to_remote(
    pipeline: Any,
    connector_id: str,
    *,
    panel_id: Optional[str] = None,
    detail_sheet_name: str = MATCHING_DETAIL_SHEET_NAME,
    matrix_sheet_name: str = MATCHING_MATRIX_SHEET_NAME,
    summary_sheet_name: str = MATCHING_SUMMARY_SHEET_NAME,
    sync_matrix_sheet: bool = True,
    verify_after_write: bool = True,
    force_overwrite: bool = False,
    split_by_species: bool = True,
    export_mode: str = EXPORT_MODE_COMPACT_MATRIX,
    include_negatives: bool = False,
    session_factory: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """推送本地配型工作簿至远端；默认矩阵主导+紧凑汇总模式（compact_matrix），支持局部实验与全量归档。"""
    clean_mode = (export_mode or EXPORT_MODE_COMPACT_MATRIX).strip().lower()
    if clean_mode not in {EXPORT_MODE_COMPACT_MATRIX, EXPORT_MODE_ARCHIVE_FULL}:
        raise ValueError(f"不支持的配型推送模式: {export_mode}")

    connector = pipeline.get_connector(connector_id)
    plugin_id = str(connector.get("plugin_id") or "")
    config = dict(connector.get("config") or {})
    clean_detail = detail_sheet_name.strip() or MATCHING_DETAIL_SHEET_NAME
    clean_matrix = matrix_sheet_name.strip() or MATCHING_MATRIX_SHEET_NAME
    clean_summary = summary_sheet_name.strip() or MATCHING_SUMMARY_SHEET_NAME

    tables = build_matching_export_tables(
        pipeline.db_path,
        panel_id=panel_id,
        include_existing_data=True,
        scope=panel_id or connector_id,
        split_by_species=split_by_species,
        export_mode=clean_mode,
        include_negatives=include_negatives,
    )
    if not split_by_species and tables["groups"]:
        tables["groups"][0]["detail_sheet_name"] = clean_detail
        tables["groups"][0]["matrix_sheet_name"] = clean_matrix
        tables["groups"][0]["summary_sheet_name"] = clean_summary

    primary_single = clean_matrix if clean_mode == EXPORT_MODE_COMPACT_MATRIX else clean_detail
    effective_sheet_id = ALL_MATCHING_SHEETS_ID if split_by_species else primary_single
    fingerprint = str(
        tables["matrix_fingerprint"]
        if clean_mode == EXPORT_MODE_COMPACT_MATRIX
        else tables["detail_fingerprint"]
    )

    if plugin_id == "local_file_sync":
        return _push_local_workbook(
            pipeline,
            connector_id,
            config,
            panel_id=panel_id,
            effective_sheet_id=effective_sheet_id,
            split_by_species=split_by_species,
            sync_matrix_sheet=sync_matrix_sheet,
            export_mode=clean_mode,
            include_negatives=include_negatives,
            tables=tables,
            fingerprint=fingerprint,
        )

    if plugin_id != "tencent_docs_browser":
        raise NotImplementedError(f"连接器类型 {plugin_id} 暂不支持推送配型表格，请使用「腾讯文档扫码直连」或「本地文件同步」。")

    browser_conn = TencentDocsBrowserConnector()
    if session_factory is None:
        status = browser_conn.get_login_status(config)
        if not status.get("logged_in"):
            return {
                "ok": False,
                "verified": False,
                "error_code": "login_required",
                "connector_id": connector_id,
                "message": "尚未完成腾讯文档扫码登录或会话已过期，请先扫码登录。",
            }

    allowed = _build_allowed_matching_sheets(
        tables,
        clean_detail,
        clean_matrix,
        tables["genus_index"],
        clean_summary=clean_summary,
    )
    ctx_cm = (
        session_factory(config, allowed_sheet_names=allowed, browser_connector=browser_conn)
        if session_factory is not None
        else TencentDocsSheetDBSession(
            config,
            allowed_sheet_names=allowed,
            browser_connector=browser_conn,
            headless=True,
        )
    )

    sync_meta: Dict[str, Any] = {}
    with (ctx_cm if hasattr(ctx_cm, "__enter__") else nullcontext(ctx_cm)) as db:
        existing_sheets = list(db.list_sheets_live())
        existing_titles = [str(s.get("title") or "").strip() for s in existing_sheets]
        sheet_meta_by_title = {
            str(s.get("title") or "").strip(): s
            for s in existing_sheets
            if str(s.get("title") or "").strip()
        }
        remote_max_rows = max((int(s.get("row_count") or 0) for s in existing_sheets), default=0)
        remote_max_cols = max((int(s.get("col_count") or 0) for s in existing_sheets), default=0)
        max_rows = min(_MAX_DYNAMIC_READ_ROWS, max(len(tables["detail_rows"]) + 200, remote_max_rows + 20, 1000))
        max_cols = min(
            _MAX_DYNAMIC_READ_COLS,
            max(40, tables["matrix_hosts"] + 10, len(tables["detail_headers"]) + 10, remote_max_cols + 4),
        )
        prefetched: Dict[str, Dict[str, Any]] = {}
        if not force_overwrite:
            local_panel_name = ""
            if panel_id:
                panel_row = MatchingStore(db_path=pipeline.db_path).get_panel(panel_id)
                local_panel_name = str((panel_row or {}).get("name") or "").strip()
            conflict_res, prefetched = _check_remote_conflict_multi(
                db,
                connector_id,
                connector,
                panel_id=panel_id,
                tables=tables,
                existing_titles=existing_titles,
                max_rows=max_rows,
                max_cols=max_cols,
                local_panel_name=local_panel_name,
                sheet_meta_by_title=sheet_meta_by_title,
            )
            if conflict_res is not None:
                return conflict_res

        connector_profile = dict(connector.get("mapping_profile") or {})
        allow_cleanup = not (
            bool(panel_id and str(panel_id).strip())
            and str(connector_profile.get("scope_mode") or "").strip() == "global"
        )
        detail_stats, matrix_stats, removed_sheets, verified = _sync_remote_groups_and_verify(
            db,
            groups=tables["groups"],
            prefetched=prefetched,
            sync_matrix_sheet=sync_matrix_sheet,
            split_by_species=split_by_species,
            export_mode=clean_mode,
            allow_stale_cleanup=allow_cleanup,
            allowed_titles=allowed,
            verify_after_write=verify_after_write,
            sheet_meta_by_title=sheet_meta_by_title,
            out_meta=sync_meta,
        )

    if hasattr(browser_conn, "invalidate_cached_export"):
        try:
            browser_conn.invalidate_cached_export(config)
        except Exception as exc:
            logger.debug("失效浏览器导出缓存忽略: %s", exc)

    updated_cells = detail_stats["updated_cells"] + matrix_stats["updated_cells"]
    skipped_unchanged = detail_stats["skipped_unchanged_cells"] + matrix_stats["skipped_unchanged_cells"]
    cleared_ranges = detail_stats["cleared_ranges"] + matrix_stats["cleared_ranges"]
    detail_names = (
        [str(g["detail_sheet_name"]) for g in tables["groups"]]
        if clean_mode == EXPORT_MODE_ARCHIVE_FULL
        else []
    )
    summary_names = [str(g["summary_sheet_name"]) for g in tables["groups"]]
    matrix_names = [str(g["matrix_sheet_name"]) for g in tables["groups"]] if sync_matrix_sheet else []

    save_error = str(sync_meta.get("save_error") or "").strip()
    if save_error or (verify_after_write and not verified):
        err_code = "save_not_confirmed" if save_error else "verify_failed"
        fail_msg = (
            save_error
            or "远端写入后回读内容与本地配型矩阵不一致（可能存在未保存、懒加载截断或尾列残留），已阻止写入完成指纹，请重试推送。"
        )
        fail_run_id = _record_push_failure_audit(
            pipeline,
            connector_id=connector_id,
            panel_id=panel_id,
            effective_sheet_id=effective_sheet_id,
            tables=tables,
            error_message=fail_msg,
            error_code=err_code,
        )
        return {
            "ok": False,
            "verified": False,
            "conflict": False,
            "error_code": err_code,
            "connector_id": connector_id,
            "run_id": fail_run_id,
            "export_mode": clean_mode,
            "split_by_species": split_by_species,
            "detail_sheet_name": effective_sheet_id,
            "matrix_sheet_name": matrix_names[0] if matrix_names else None,
            "detail_sheet_names": detail_names or summary_names,
            "summary_sheet_names": summary_names,
            "matrix_sheet_names": matrix_names,
            "sheet_groups": [
                {
                    "group_code": g["group_code"],
                    "group_label": g["group_label"],
                    "detail_sheet_name": g["detail_sheet_name"],
                    "summary_sheet_name": g["summary_sheet_name"],
                    "matrix_sheet_name": g["matrix_sheet_name"] if sync_matrix_sheet else None,
                    "assay_count": g["assay_count"],
                    "summary_count": g["summary_count"],
                }
                for g in tables["groups"]
            ],
            "removed_legacy_sheets": removed_sheets,
            "pushed_assay_count": tables["assay_count"],
            "summary_count": tables.get("summary_count", 0),
            "matrix_phages": tables["matrix_phages"],
            "matrix_hosts": tables["matrix_hosts"],
            "updated_cells": updated_cells,
            "detail_updated_cells": detail_stats["updated_cells"],
            "matrix_updated_cells": matrix_stats["updated_cells"],
            "skipped_unchanged_cells": skipped_unchanged,
            "cleared_ranges": cleared_ranges,
            "force_overwritten": force_overwrite,
            "fingerprint": fingerprint,
            "message": fail_msg,
        }

    run_id = _record_push_audit_and_connector_state(
        pipeline,
        connector_id=connector_id,
        panel_id=panel_id,
        effective_sheet_id=effective_sheet_id,
        tables=tables,
        fingerprint=fingerprint,
        removed_legacy_sheets=removed_sheets,
    )
    return {
        "ok": True,
        "verified": verified,
        "conflict": False,
        "connector_id": connector_id,
        "run_id": run_id,
        "export_mode": clean_mode,
        "split_by_species": split_by_species,
        "detail_sheet_name": effective_sheet_id,
        "matrix_sheet_name": matrix_names[0] if matrix_names else None,
        "detail_sheet_names": detail_names or summary_names,
        "summary_sheet_names": summary_names,
        "matrix_sheet_names": matrix_names,
        "sheet_groups": [
            {
                "group_code": g["group_code"],
                "group_label": g["group_label"],
                "detail_sheet_name": g["detail_sheet_name"],
                "summary_sheet_name": g["summary_sheet_name"],
                "matrix_sheet_name": g["matrix_sheet_name"] if sync_matrix_sheet else None,
                "assay_count": g["assay_count"],
                "summary_count": g["summary_count"],
            }
            for g in tables["groups"]
        ],
        "removed_legacy_sheets": removed_sheets,
        "pushed_assay_count": tables["assay_count"],
        "summary_count": tables.get("summary_count", 0),
        "matrix_phages": tables["matrix_phages"],
        "matrix_hosts": tables["matrix_hosts"],
        "updated_cells": updated_cells,
        "detail_updated_cells": detail_stats["updated_cells"],
        "matrix_updated_cells": matrix_stats["updated_cells"],
        "skipped_unchanged_cells": skipped_unchanged,
        "cleared_ranges": cleared_ranges,
        "force_overwritten": force_overwrite,
        "fingerprint": fingerprint,
        "message": _build_remote_push_summary_message(
            int(tables["assay_count"]),
            len(tables["groups"]),
            updated_cells,
            skipped_unchanged,
            cleared_ranges,
            len(removed_sheets),
        ),
    }


MATCHING_EXTRA_COLUMN_SPECS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("表型标记", ("表型标记", "phenotype_flags", "形态标记", "晕环/混浊")),
    ("读板时点", ("读板时点", "read_timepoint", "培养时长", "观测时点")),
)


def _compute_missing_extra_columns(headers: Sequence[str]) -> Tuple[List[str], int]:
    """根据已有第 1 行表头计算缺失的独立扩展列及安全起始列下标（不覆盖自定义尾列）。"""
    trimmed = [str(h or "").strip() for h in headers]
    last_nonempty = -1
    existing_lower: set[str] = set()
    for idx, text in enumerate(trimmed):
        if text:
            last_nonempty = idx
            existing_lower.add(text.lower())

    missing: List[str] = []
    for canonical, aliases in MATCHING_EXTRA_COLUMN_SPECS:
        if any(alias.lower() in existing_lower for alias in aliases):
            continue
        missing.append(canonical)
    start_col = max(last_nonempty + 1, 17) if last_nonempty >= 0 else 17
    return missing, start_col


def _ensure_local_workbook_matching_columns(
    connector_id: str,
    config: Mapping[str, Any],
) -> Dict[str, Any]:
    file_path_str = str(config.get("path") or config.get("file_path") or "").strip()
    if not file_path_str:
        raise ValueError("本地文件同步连接器缺少 path 配置")
    target_path = Path(file_path_str)
    if not target_path.exists():
        raise FileNotFoundError(f"本地同步工作簿不存在: {target_path}")

    import openpyxl

    wb = openpyxl.load_workbook(target_path)
    checked_sheets = 0
    updated_sheets: List[Dict[str, Any]] = []
    skipped_sheets: List[str] = []
    total_added = 0

    for ws in wb.worksheets:
        title = str(ws.title or "").strip()
        if not _is_candidate_remote_detail_sheet(title):
            continue
        first_row = [
            "" if cell is None else str(cell).strip()
            for cell in next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        ]
        if not first_row or not is_matching_detail_sheet(title, first_row):
            continue
        checked_sheets += 1
        missing, start_col = _compute_missing_extra_columns(first_row)
        if not missing:
            skipped_sheets.append(title)
            continue
        for offset, col_name in enumerate(missing):
            ws.cell(row=1, column=start_col + offset + 1, value=col_name)
        updated_sheets.append(
            {
                "sheet_name": title,
                "added_columns": missing,
                "start_col": start_col + 1,
            }
        )
        total_added += len(missing)

    if total_added > 0:
        wb.save(target_path)

    msg = (
        f"已为本地工作簿 {len(updated_sheets)} 张配型明细表补齐表头列（新增 {total_added} 列）。"
        if total_added > 0
        else f"已核验 {checked_sheets} 张配型明细表，均已具备「表型标记」与「读板时点」列，无需重复构造。"
    )
    return {
        "ok": True,
        "connector_id": connector_id,
        "checked_sheets": checked_sheets,
        "updated_sheets": updated_sheets,
        "skipped_sheets": skipped_sheets,
        "added_cells": total_added,
        "total_added_columns": total_added,
        "message": msg,
    }


def ensure_remote_matching_columns(
    pipeline: Any,
    connector_id: str,
    *,
    session_factory: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """为远端所有配型明细工作表无损预先构造缺失的新列（表型标记、读板时点），仅写第 1 行表头、不动数据行。"""
    connector = pipeline.get_connector(connector_id)
    plugin_id = str(connector.get("plugin_id") or "")
    config = dict(connector.get("config") or {})

    if plugin_id == "local_file_sync":
        return _ensure_local_workbook_matching_columns(connector_id, config)

    if plugin_id != "tencent_docs_browser":
        raise NotImplementedError(
            f"连接器类型 {plugin_id} 暂不支持远端构造列，请使用「腾讯文档扫码直连」或「本地文件同步」。"
        )

    browser_conn = TencentDocsBrowserConnector()
    if session_factory is None:
        status = browser_conn.get_login_status(config)
        if not status.get("logged_in"):
            return {
                "ok": False,
                "error_code": "login_required",
                "connector_id": connector_id,
                "message": "尚未完成腾讯文档扫码登录或会话已过期，请先扫码登录。",
            }

    ctx_cm = (
        session_factory(config, allowed_sheet_names=None, browser_connector=browser_conn)
        if session_factory is not None
        else TencentDocsSheetDBSession(
            config,
            allowed_sheet_names=None,
            browser_connector=browser_conn,
            headless=True,
        )
    )

    checked_sheets = 0
    updated_sheets: List[Dict[str, Any]] = []
    skipped_sheets: List[str] = []
    total_added = 0

    with (ctx_cm if hasattr(ctx_cm, "__enter__") else nullcontext(ctx_cm)) as db:
        sheets_meta = list(db.list_sheets_live())
        for meta in sheets_meta:
            title = str(meta.get("title") or "").strip()
            if not _is_candidate_remote_detail_sheet(title):
                continue
            live = db.read_sheet_live(title, max_rows=2, max_cols=40)
            headers = [str(h or "").strip() for h in (live.get("headers") or [])]
            if not headers or not is_matching_detail_sheet(title, headers):
                continue
            checked_sheets += 1
            missing, start_col = _compute_missing_extra_columns(headers)
            if not missing:
                skipped_sheets.append(title)
                continue

            required_cols = start_col + len(missing)
            cur_col_cap = int(meta.get("col_count") or 0)
            if cur_col_cap > 0 and required_cols > cur_col_cap and hasattr(db, "insert_cols"):
                ins_res = db.insert_cols(
                    title,
                    cur_col_cap - 1,
                    required_cols - cur_col_cap + 2,
                    position="after",
                )
                if not ins_res.ok:
                    raise RuntimeError(ins_res.error or f"工作表「{title}」扩展列数失败")

            updates = [
                CellUpdate(row=0, col=start_col + offset, value=col_name)
                for offset, col_name in enumerate(missing)
            ]
            w_res = db.batch_set_cells(title, updates)
            if not w_res.ok:
                raise RuntimeError(w_res.error or f"工作表「{title}」写入扩展表头失败")

            updated_sheets.append(
                {
                    "sheet_name": title,
                    "added_columns": missing,
                    "start_col": start_col + 1,
                }
            )
            total_added += len(missing)

        if total_added > 0 and hasattr(db, "wait_until_saved"):
            db.wait_until_saved(timeout_sec=15.0)

    if total_added > 0 and hasattr(browser_conn, "invalidate_cached_export"):
        try:
            browser_conn.invalidate_cached_export(config)
        except Exception as exc:
            logger.debug("补列后失效浏览器导出缓存忽略: %s", exc)

    if total_added > 0:
        detail_desc = "、".join(
            f"{item['sheet_name']}（+{','.join(item['added_columns'])}）"
            for item in updated_sheets[:6]
        )
        if len(updated_sheets) > 6:
            detail_desc += f" 等 {len(updated_sheets)} 张表"
        message = f"已为远端 {len(updated_sheets)} 张配型明细表预先构造新列（不动业务数据）：{detail_desc}。"
    else:
        message = f"已核验远端 {checked_sheets} 张配型明细表，均已具备「表型标记」与「读板时点」列。"

    return {
        "ok": True,
        "connector_id": connector_id,
        "checked_sheets": checked_sheets,
        "updated_sheets": updated_sheets,
        "skipped_sheets": skipped_sheets,
        "added_cells": total_added,
        "total_added_columns": total_added,
        "message": message,
    }
