# -*- coding: utf-8 -*-
"""
Phase 3A/3B 腾讯文档稳定身份对账、回写漂移硬门禁与实时裂解矩阵聚合引擎。

核心原则：
1. 绝不以 `remote_excel_row` 作为关联主键，仅作位置缓存与漂移检测依据；
2. 优先按 `remote_record_id` 精确锚定，次按规范化大写 `sample_code` 锚定；
3. 回写前必须通过 `validate_writeback_plan` 校验，存在占行冲突、消失或身份分裂时强拦截；
4. 直接基于 `phage_host_assays` 实时聚合成双向裂解矩阵，自动忽略软删除记录。
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# 内置表头别名表（统一小写与去除空白后查表）
_BUILTIN_HEADER_ALIAS_GROUPS: Dict[str, Tuple[str, ...]] = {
    "remote_record_id": (
        "remote_record_id",
        "remoterecordid",
        "record_id",
        "recordid",
        "row_id",
        "rowid",
        "_remote_record_id",
        "__record_id",
        "记录id",
        "行记录id",
        "腾讯文档记录id",
        "远端记录id",
        "稳定身份id",
    ),
    "sample_code": (
        "sample_code",
        "samplecode",
        "strain_code",
        "phage_code",
        "code",
        "菌株编号",
        "噬菌体编号",
        "毒株编号",
        "标准编号",
        "入库编号",
        "样本编号",
        "保藏编号",
        "保藏号",
        "编号",
    ),
    "original_code": (
        "original_code",
        "originalcode",
        "orig_code",
        "strain",
        "菌株原编号",
        "原编号",
        "原编号(其他来源需填)",
        "原编号（其他来源需填）",
        "原始编号",
        "噬菌体原始编号",
        "毒株原始编号",
        "株号",
    ),
    "species": (
        "species",
        "species_name",
        "taxon",
        "物种",
        "种名",
        "物种名",
        "菌种名",
        "宿主物种",
        "种属",
    ),
    "species_cn": (
        "species_cn",
        "speciescn",
        "cn_name",
        "中文种名",
        "中文名",
        "物种中文名",
        "种中文名",
    ),
    "species_latin": (
        "species_latin",
        "specieslatin",
        "latin_name",
        "scientific_name",
        "拉丁学名",
        "拉丁名",
        "学名",
    ),
    "box_id": (
        "box_id",
        "boxid",
        "box_code",
        "boxcode",
        "冻存盒",
        "冻存盒号",
        "逻辑盒号",
        "盒号",
    ),
    "position": (
        "position",
        "storage_location",
        "location",
        "slot",
        "slots",
        "保存位置",
        "冻存位置",
        "孔位",
        "位置",
        "盒内孔位",
        "管位",
    ),
    "source": (
        "source",
        "raw_origin",
        "origin",
        "菌株来源",
        "毒株来源",
        "噬菌体来源",
        "分离来源",
        "来源",
    ),
    "host": (
        "host",
        "host_sample",
        "host_strain",
        "host_code",
        "host_strain_code",
        "宿主",
        "宿主菌",
        "宿主样本",
        "宿主名称",
        "宿主菌编号",
        "最适宿主菌编号",
        "初始宿主菌编号",
    ),
    "collection_date": (
        "collection_date",
        "collectiondate",
        "storage_date",
        "storagedate",
        "date",
        "入库时间",
        "入库日期",
        "采集日期",
        "分离日期",
        "测定日期",
        "日期",
    ),
    "remote_excel_row": (
        "remote_excel_row",
        "excel_row",
        "row_number",
        "row_num",
        "row_index",
        "row",
        "_row_number",
        "__row_number",
        "行号",
        "excel行号",
        "表格行号",
    ),
    "name": (
        "name",
        "sample_name",
        "strain_name",
        "phage_name",
        "名称",
        "样本名称",
        "菌株名",
        "噬菌体名称",
    ),
    "notes": (
        "notes",
        "note",
        "remark",
        "remarks",
        "备注",
        "备注说明",
    ),
    "sample_type": (
        "sample_type",
        "sampletype",
        "type",
        "样本类型",
        "类型",
    ),
    "source_sheet": (
        "source_sheet",
        "remote_sheet",
        "__source_sheet",
        "所属分表",
        "分表",
    ),
}

# 点滴法裂解等级到数值评分映射（与 biobank.matching_analytics 保持一致）
SPOT_GRADE_TO_SCORE: Dict[str, int] = {
    "CL": 5,
    "+++": 4,
    "++": 3,
    "+": 2,
    "±": 1,
    "+/-": 1,
    "-": 0,
}


def _normalize_header_token(header: str) -> str:
    """规范化表头键名用于别名查找。"""
    cleaned = str(header or "").strip()
    cleaned = cleaned.replace("（", "(").replace("）", ")")
    cleaned = "".join(cleaned.split())
    return cleaned.lower()


def _build_alias_lookup(header_aliases: Optional[Mapping[str, str]]) -> Dict[str, str]:
    """合并内置表头别名与调用方自定义别名，自定义别名优先生效。"""
    lookup: Dict[str, str] = {}
    for canonical, aliases in _BUILTIN_HEADER_ALIAS_GROUPS.items():
        lookup[_normalize_header_token(canonical)] = canonical
        for alias in aliases:
            lookup[_normalize_header_token(alias)] = canonical
    if header_aliases:
        for raw_key, canonical_target in header_aliases.items():
            token = _normalize_header_token(raw_key)
            target = str(canonical_target or "").strip()
            if token and target:
                lookup[token] = target
    return lookup


def _clean_text(value: Any) -> str:
    """将任意单元格值规整为去首尾空白的字符串。"""
    if value is None:
        return ""
    return str(value).strip()


def _normalize_sample_code(value: Any) -> str:
    """规范化标准样本编号：去首尾空白并转为大写。"""
    return _clean_text(value).upper()


def _parse_int_or_none(value: Any) -> Optional[int]:
    """安全解析 1-based 行号；无效或空值返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = int(float(text))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def normalize_sheet_row(
    raw_row: Mapping[str, Any],
    *,
    row_number: Optional[int] = None,
    header_aliases: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    将腾讯文档变体中英表头行归一化为标准字段结构，并保留 `remote_excel_row` 行号缓存。

    `header_aliases` 支持调用方传入 `{原始列名: 标准字段名}` 动态扩充或覆盖内置映射。
    """
    lookup = _build_alias_lookup(header_aliases)
    normalized: Dict[str, Any] = {
        "remote_record_id": "",
        "sample_code": "",
        "remote_excel_row": None,
    }

    for raw_key, raw_val in raw_row.items():
        key_str = str(raw_key or "").strip()
        if not key_str:
            continue
        canonical = lookup.get(_normalize_header_token(key_str))
        if canonical is None:
            if key_str not in normalized:
                normalized[key_str] = _clean_text(raw_val) if isinstance(raw_val, str) else raw_val
            continue

        if canonical == "remote_excel_row":
            parsed_row = _parse_int_or_none(raw_val)
            if parsed_row is not None and normalized["remote_excel_row"] is None:
                normalized["remote_excel_row"] = parsed_row
        elif canonical == "sample_code":
            code_val = _normalize_sample_code(raw_val)
            if code_val or not normalized["sample_code"]:
                normalized["sample_code"] = code_val
        elif canonical == "remote_record_id":
            rec_val = _clean_text(raw_val)
            if rec_val or not normalized["remote_record_id"]:
                normalized["remote_record_id"] = rec_val
        else:
            text_val = _clean_text(raw_val)
            if text_val or canonical not in normalized:
                normalized[canonical] = text_val

    if row_number is not None:
        explicit_row = _parse_int_or_none(row_number)
        if explicit_row is not None:
            normalized["remote_excel_row"] = explicit_row

    return normalized


def _index_sheet_rows_for_reconcile(
    norm_rows: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], set[str], set[str]]:
    """筛查表格内重复 `remote_record_id` 或 `sample_code` 锚点，隔离异常行。"""
    rec_counts: Dict[str, int] = {}
    code_counts: Dict[str, int] = {}
    for row in norm_rows:
        rec_id = _clean_text(row.get("remote_record_id"))
        code = _normalize_sample_code(row.get("sample_code"))
        if rec_id:
            rec_counts[rec_id] = rec_counts.get(rec_id, 0) + 1
        if code:
            code_counts[code] = code_counts.get(code, 0) + 1

    duplicate_anchors: List[Dict[str, Any]] = []
    valid_rows: List[Dict[str, Any]] = []
    dup_rec_ids: set[str] = set()
    dup_codes: set[str] = set()

    for row in norm_rows:
        rec_id = _clean_text(row.get("remote_record_id"))
        code = _normalize_sample_code(row.get("sample_code"))
        dup_reasons: List[str] = []
        if rec_id and rec_counts.get(rec_id, 0) > 1:
            dup_reasons.append(f"重复 remote_record_id: {rec_id}")
            dup_rec_ids.add(rec_id)
        if code and code_counts.get(code, 0) > 1:
            dup_reasons.append(f"重复 sample_code: {code}")
            dup_codes.add(code)

        if dup_reasons:
            duplicate_anchors.append(
                {
                    "sheet_row": row.get("remote_excel_row"),
                    "remote_record_id": rec_id,
                    "sample_code": code,
                    "reason": "；".join(dup_reasons),
                    "row": row,
                }
            )
        else:
            valid_rows.append(row)

    return valid_rows, duplicate_anchors, dup_rec_ids, dup_codes


def _compare_sample_fields(
    db_sample: Mapping[str, Any],
    sheet_row: Mapping[str, Any],
    compare_fields: Sequence[str],
) -> Dict[str, Dict[str, str]]:
    """对比数据库样本与表格行指定字段差异。"""
    diffs: Dict[str, Dict[str, str]] = {}
    for field in compare_fields:
        db_val = _clean_text(db_sample.get(field))
        sheet_val = _clean_text(sheet_row.get(field))
        if db_val != sheet_val:
            diffs[field] = {"db": db_val, "sheet": sheet_val}
    return diffs


def _build_matched_entry(
    db_sample: Mapping[str, Any],
    sheet_row: Mapping[str, Any],
    matched_by: str,
    compare_fields: Sequence[str],
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """构造单条成功锚定记录及可选的 `row_drifted` 缓存刷新明细。"""
    sample_id = _clean_text(db_sample.get("id") or db_sample.get("sample_id"))
    db_code = _normalize_sample_code(db_sample.get("sample_code"))
    sheet_code = _normalize_sample_code(sheet_row.get("sample_code"))
    effective_code = db_code or sheet_code
    effective_rec_id = _clean_text(sheet_row.get("remote_record_id")) or _clean_text(
        db_sample.get("remote_record_id")
    )

    db_row_cache = _parse_int_or_none(db_sample.get("remote_excel_row"))
    actual_sheet_row = _parse_int_or_none(sheet_row.get("remote_excel_row"))
    row_drifted = actual_sheet_row is not None and actual_sheet_row != db_row_cache
    changed_fields = _compare_sample_fields(db_sample, sheet_row, compare_fields)

    matched_item: Dict[str, Any] = {
        "sample_id": sample_id,
        "sample_code": effective_code,
        "sheet_sample_code": sheet_code,
        "remote_record_id": effective_rec_id,
        "matched_by": matched_by,
        "db_row_cache": db_row_cache,
        "sheet_row": actual_sheet_row,
        "row_drifted": row_drifted,
        "changed_fields": changed_fields,
    }
    drift_item: Optional[Dict[str, Any]] = None
    if row_drifted:
        drift_item = {
            "sample_id": sample_id,
            "sample_code": effective_code,
            "remote_record_id": effective_rec_id,
            "matched_by": matched_by,
            "old_excel_row": db_row_cache,
            "new_excel_row": actual_sheet_row,
        }
    return matched_item, drift_item


def _prepare_active_db_samples(db_samples: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """过滤掉已软删除的库内样本并按原始顺序返回。"""
    active: List[Dict[str, Any]] = []
    for sample in db_samples:
        if _clean_text(sample.get("deleted_at")):
            continue
        active.append(dict(sample))
    return active


def reconcile_sheet_rows_with_db(
    sheet_rows: Sequence[Dict[str, Any]],
    db_samples: Sequence[Dict[str, Any]],
    *,
    header_aliases: Optional[Dict[str, str]] = None,
    compare_fields: Sequence[str] = ("species", "original_code", "box_id", "position"),
) -> Dict[str, Any]:
    """
    只读对账：将腾讯文档导出行与云端/本地数据库样本按稳定身份锚定匹配。

    匹配优先级：
    1. 第一轮全表优先按 `remote_record_id` 精确匹配；
    2. 第二轮按规范化大写 `sample_code` 锚定匹配；
    绝不以 `remote_excel_row` 作为关联依据，仅检测行号漂移输出 `row_drifted`。
    """
    norm_rows = [normalize_sheet_row(row, header_aliases=header_aliases) for row in sheet_rows]
    valid_rows, duplicate_anchors, dup_rec_ids, dup_codes = _index_sheet_rows_for_reconcile(norm_rows)
    active_db = _prepare_active_db_samples(db_samples)

    db_by_rec: Dict[str, int] = {}
    db_by_code: Dict[str, int] = {}
    for idx, sample in enumerate(active_db):
        rec_id = _clean_text(sample.get("remote_record_id"))
        code = _normalize_sample_code(sample.get("sample_code"))
        if rec_id and rec_id not in db_by_rec:
            db_by_rec[rec_id] = idx
        if code and code not in db_by_code:
            db_by_code[code] = idx

    matched_sheet_indices: set[int] = set()
    matched_db_indices: set[int] = set()
    matched: List[Dict[str, Any]] = []
    row_drifted: List[Dict[str, Any]] = []

    # 第一优先级：全表按 remote_record_id 精确匹配
    for s_idx, s_row in enumerate(valid_rows):
        rec_id = _clean_text(s_row.get("remote_record_id"))
        if not rec_id or rec_id not in db_by_rec:
            continue
        d_idx = db_by_rec[rec_id]
        if d_idx in matched_db_indices:
            continue
        matched_sheet_indices.add(s_idx)
        matched_db_indices.add(d_idx)
        item, drift = _build_matched_entry(active_db[d_idx], s_row, "remote_record_id", compare_fields)
        matched.append(item)
        if drift is not None:
            row_drifted.append(drift)

    # 第二优先级：按规范化大写 sample_code 锚定剩余记录
    for s_idx, s_row in enumerate(valid_rows):
        if s_idx in matched_sheet_indices:
            continue
        code = _normalize_sample_code(s_row.get("sample_code"))
        if not code or code not in db_by_code:
            continue
        d_idx = db_by_code[code]
        if d_idx in matched_db_indices:
            continue
        matched_sheet_indices.add(s_idx)
        matched_db_indices.add(d_idx)
        item, drift = _build_matched_entry(active_db[d_idx], s_row, "sample_code", compare_fields)
        matched.append(item)
        if drift is not None:
            row_drifted.append(drift)

    only_in_sheet = [
        {
            "sheet_row": row.get("remote_excel_row"),
            "sample_code": _normalize_sample_code(row.get("sample_code")),
            "remote_record_id": _clean_text(row.get("remote_record_id")),
            "row": row,
        }
        for s_idx, row in enumerate(valid_rows)
        if s_idx not in matched_sheet_indices
    ]

    only_in_db: List[Dict[str, Any]] = []
    for d_idx, sample in enumerate(active_db):
        if d_idx in matched_db_indices:
            continue
        rec_id = _clean_text(sample.get("remote_record_id"))
        code = _normalize_sample_code(sample.get("sample_code"))
        # 若表格因重复异常被隔离，不应误报为“表格中已删除”
        if (rec_id and rec_id in dup_rec_ids) or (code and code in dup_codes):
            continue
        only_in_db.append(
            {
                "sample_id": _clean_text(sample.get("id") or sample.get("sample_id")),
                "sample_code": code,
                "remote_record_id": rec_id,
                "db_row_cache": _parse_int_or_none(sample.get("remote_excel_row")),
                "sample": sample,
            }
        )

    summary = {
        "matched_count": len(matched),
        "drifted_count": len(row_drifted),
        "field_diff_count": sum(1 for item in matched if item["changed_fields"]),
        "only_in_sheet_count": len(only_in_sheet),
        "only_in_db_count": len(only_in_db),
        "duplicate_count": len(duplicate_anchors),
    }

    return {
        "matched": matched,
        "row_drifted": row_drifted,
        "only_in_sheet": only_in_sheet,
        "only_in_db": only_in_db,
        "duplicate_anchors": duplicate_anchors,
        "summary": summary,
    }


def _build_sheet_anchor_indices(
    norm_rows: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, List[Dict[str, Any]]], Dict[int, Dict[str, Any]]]:
    """为当前表格行构建稳定身份索引与行号占行索引。"""
    by_rec: Dict[str, List[Dict[str, Any]]] = {}
    by_code: Dict[str, List[Dict[str, Any]]] = {}
    by_row_num: Dict[int, Dict[str, Any]] = {}

    for row in norm_rows:
        rec_id = _clean_text(row.get("remote_record_id"))
        code = _normalize_sample_code(row.get("sample_code"))
        excel_row = _parse_int_or_none(row.get("remote_excel_row"))
        if rec_id:
            by_rec.setdefault(rec_id, []).append(row)
        if code:
            by_code.setdefault(code, []).append(row)
        if excel_row is not None and excel_row not in by_row_num:
            by_row_num[excel_row] = row

    return by_rec, by_code, by_row_num


def _make_blocked_write(
    base_payload: Dict[str, Any],
    reason: str,
    *,
    actual_excel_row: Optional[int] = None,
) -> Dict[str, Any]:
    """构造被硬门禁拦截的回写条目。"""
    return {
        **base_payload,
        "actual_excel_row": actual_excel_row,
        "target_excel_row": None,
        "status": "drift_blocked",
        "reason": reason,
    }


def _validate_single_write(
    plan: Mapping[str, Any],
    by_rec: Mapping[str, List[Dict[str, Any]]],
    by_code: Mapping[str, List[Dict[str, Any]]],
    by_row_num: Mapping[int, Dict[str, Any]],
) -> Tuple[str, Dict[str, Any]]:
    """校验单条回写计划的稳定身份锚定与行漂移状态。"""
    entity_id = _clean_text(plan.get("entity_id"))
    sample_code = _normalize_sample_code(plan.get("sample_code"))
    remote_record_id = _clean_text(plan.get("remote_record_id"))
    expected_row = _parse_int_or_none(plan.get("expected_excel_row"))
    fields = dict(plan.get("fields") or {})

    base_payload: Dict[str, Any] = {
        "entity_id": entity_id,
        "sample_code": sample_code,
        "remote_record_id": remote_record_id,
        "expected_excel_row": expected_row,
        "fields": fields,
    }

    if not remote_record_id and not sample_code:
        return "blocked", _make_blocked_write(
            base_payload,
            "回写计划缺少稳定身份标识（remote_record_id 与 sample_code 均为空）",
        )

    rec_hits = by_rec.get(remote_record_id, []) if remote_record_id else []
    code_hits = by_code.get(sample_code, []) if sample_code else []

    if len(rec_hits) > 1:
        return "blocked", _make_blocked_write(
            base_payload,
            f"表格存在重复 remote_record_id 锚点: {remote_record_id}",
        )
    if len(code_hits) > 1 and not rec_hits:
        return "blocked", _make_blocked_write(
            base_payload,
            f"表格存在重复 sample_code 锚点: {sample_code}",
        )

    if len(rec_hits) == 1 and len(code_hits) == 1 and rec_hits[0] is not code_hits[0]:
        return "blocked", _make_blocked_write(
            base_payload,
            "remote_record_id 与 sample_code 在表格中指向不同行，存在身份分裂冲突",
        )

    target_row: Optional[Dict[str, Any]] = None
    matched_by = ""
    if len(rec_hits) == 1:
        target_row = rec_hits[0]
        matched_by = "remote_record_id"
    elif len(code_hits) == 1:
        candidate = code_hits[0]
        candidate_rec = _clean_text(candidate.get("remote_record_id"))
        if remote_record_id and candidate_rec and candidate_rec != remote_record_id:
            return "blocked", _make_blocked_write(
                base_payload,
                f"目标编号 {sample_code} 所在行的 remote_record_id({candidate_rec}) 与预期({remote_record_id})冲突",
                actual_excel_row=_parse_int_or_none(candidate.get("remote_excel_row")),
            )
        target_row = candidate
        matched_by = "sample_code"

    if target_row is None:
        occupant = by_row_num.get(expected_row) if expected_row is not None else None
        if occupant is not None:
            occ_code = _normalize_sample_code(occupant.get("sample_code"))
            occ_rec = _clean_text(occupant.get("remote_record_id"))
            return "blocked", _make_blocked_write(
                base_payload,
                f"原目标行 {expected_row} 已被其他样本占用({occ_code or occ_rec})，且当前身份未在表格中找到",
            )
        return "blocked", _make_blocked_write(
            base_payload,
            "目标样本在当前表格中已消失（可能已被人工删除）",
        )

    actual_row = _parse_int_or_none(target_row.get("remote_excel_row"))
    if actual_row is None:
        return "blocked", _make_blocked_write(
            base_payload,
            "表格匹配行缺少有效的 1-based 行号缓存",
        )

    if expected_row is not None and actual_row == expected_row:
        return "approved", {
            **base_payload,
            "matched_by": matched_by,
            "actual_excel_row": actual_row,
            "target_excel_row": actual_row,
            "status": "approved",
        }

    return "reanchored", {
        **base_payload,
        "matched_by": matched_by,
        "actual_excel_row": actual_row,
        "target_excel_row": actual_row,
        "status": "reanchored",
        "reason": f"目标行号已从 {expected_row} 漂移至 {actual_row}，需确认新行号后回写",
    }


def validate_writeback_plan(
    planned_writes: Sequence[Dict[str, Any]],
    current_sheet_rows: Sequence[Dict[str, Any]],
    *,
    header_aliases: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Phase 3B 受控回写前置硬门禁校验。

    - 若目标身份行号未漂移，归入 `approved_writes`；
    - 若目标身份在别行重新锚定，归入 `reanchored_writes`（附真实新行号）；
    - 若发生原行被他人占用且失联、已删除、重复锚点、身份分裂或跨计划同位冲突，强拦截为 `drift_blocked`。
    """
    norm_rows = [normalize_sheet_row(row, header_aliases=header_aliases) for row in current_sheet_rows]
    by_rec, by_code, by_row_num = _build_sheet_anchor_indices(norm_rows)

    approved_writes: List[Dict[str, Any]] = []
    reanchored_writes: List[Dict[str, Any]] = []
    blocked_writes: List[Dict[str, Any]] = []

    for plan in planned_writes:
        bucket, result = _validate_single_write(plan, by_rec, by_code, by_row_num)
        if bucket == "approved":
            approved_writes.append(result)
        elif bucket == "reanchored":
            reanchored_writes.append(result)
        else:
            blocked_writes.append(result)

    # 检测多条回写计划并发指向同一实际表格行号的冲突
    row_claim_counts: Dict[int, int] = {}
    for item in (*approved_writes, *reanchored_writes):
        t_row = item.get("target_excel_row")
        if isinstance(t_row, int):
            row_claim_counts[t_row] = row_claim_counts.get(t_row, 0) + 1

    conflicted_rows = {row_num for row_num, cnt in row_claim_counts.items() if cnt > 1}
    if conflicted_rows:
        approved_writes, reanchored_writes, extra_blocked = _isolate_row_claim_conflicts(
            approved_writes, reanchored_writes, conflicted_rows
        )
        blocked_writes.extend(extra_blocked)

    return {
        "safe_to_write": len(blocked_writes) == 0,
        "approved_writes": approved_writes,
        "reanchored_writes": reanchored_writes,
        "blocked_writes": blocked_writes,
        "summary": {
            "total": len(planned_writes),
            "approved_count": len(approved_writes),
            "reanchored_count": len(reanchored_writes),
            "blocked_count": len(blocked_writes),
            "requires_reanchor_confirmation": len(reanchored_writes) > 0,
        },
    }


def _isolate_row_claim_conflicts(
    approved_writes: List[Dict[str, Any]],
    reanchored_writes: List[Dict[str, Any]],
    conflicted_rows: set[int],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """将多条回写计划冲突指向同一目标行号的条目全部拦截。"""
    kept_approved: List[Dict[str, Any]] = []
    kept_reanchored: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []

    for item in approved_writes:
        if item.get("target_excel_row") in conflicted_rows:
            blocked.append(
                {
                    **item,
                    "target_excel_row": None,
                    "status": "drift_blocked",
                    "reason": f"多条回写计划冲突指向同一目标行 {item.get('actual_excel_row')}",
                }
            )
        else:
            kept_approved.append(item)

    for item in reanchored_writes:
        if item.get("target_excel_row") in conflicted_rows:
            blocked.append(
                {
                    **item,
                    "target_excel_row": None,
                    "status": "drift_blocked",
                    "reason": f"多条回写计划冲突指向同一目标行 {item.get('actual_excel_row')}",
                }
            )
        else:
            kept_reanchored.append(item)

    return kept_approved, kept_reanchored, blocked


def _resolve_assay_score_and_grade(assay: Mapping[str, Any]) -> Tuple[Optional[float], str]:
    """解析单条配型明细的裂解评分与点滴法等级。"""
    spot_grade = _clean_text(assay.get("spot_grade"))
    raw_score = assay.get("lysis_score")
    if raw_score is not None and str(raw_score).strip() != "":
        try:
            score_val = float(raw_score)
            return score_val, spot_grade
        except (TypeError, ValueError):
            pass

    if spot_grade:
        mapped = SPOT_GRADE_TO_SCORE.get(spot_grade.upper(), SPOT_GRADE_TO_SCORE.get(spot_grade))
        if mapped is not None:
            return float(mapped), spot_grade

    return None, spot_grade


def _format_score(score: float) -> int | float:
    """整型分值保持 int，小数保留三位。"""
    if score.is_integer():
        return int(score)
    return round(score, 3)


def _aggregate_pair_bucket(
    phage_key: str,
    host_key: str,
    bucket: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """聚合单个 `(phage, host)` 组合下的多复孔/多批次试验记录。"""
    scores: List[float] = []
    best_score = -1.0
    best_grade = ""
    best_grade_rank = -1
    latest_date = ""
    latest_score: Optional[float] = None
    assay_ids: List[str] = []

    for row in bucket:
        aid = _clean_text(row.get("id"))
        if aid:
            assay_ids.append(aid)
        score_val, grade_val = _resolve_assay_score_and_grade(row)
        date_text = _clean_text(row.get("assay_date") or row.get("updated_at") or row.get("created_at"))
        if score_val is not None:
            scores.append(score_val)
            grade_rank = SPOT_GRADE_TO_SCORE.get(grade_val.upper(), SPOT_GRADE_TO_SCORE.get(grade_val, -1))
            if score_val > best_score or (score_val == best_score and grade_rank > best_grade_rank):
                best_score = score_val
                best_grade = grade_val
                best_grade_rank = grade_rank
            if not latest_date or date_text >= latest_date:
                latest_date = date_text
                latest_score = score_val
        elif not best_grade and grade_val:
            best_grade = grade_val

    max_score_val = max(scores) if scores else 0.0
    avg_score_val = round(sum(scores) / len(scores), 4) if scores else 0.0
    max_formatted = _format_score(max_score_val)
    latest_formatted = _format_score(latest_score) if latest_score is not None else max_formatted

    return {
        "phage_key": phage_key,
        "host_key": host_key,
        "max_lysis_score": max_formatted,
        "avg_lysis_score": avg_score_val,
        "latest_lysis_score": latest_formatted,
        "replicate_count": len(bucket),
        "best_spot_grade": best_grade,
        "is_positive": max_score_val >= 2.0,
        "latest_assay_date": latest_date,
        "assay_ids": assay_ids,
    }


def aggregate_phage_host_matrix(assays: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """
    基于 `phage_host_assays` 明细行实时聚合成双向裂解矩阵。

    - 自动跳过 `deleted_at` 非空行；
    - 按 `(phage_code/phage_sample_id) × (host_strain_code/host_name)` 聚合多复孔与多批次；
    - 输出行头 `phages`、列头 `hosts`、稀疏+二维索引 `cells` 与统计摘要 `stats`。
    """
    skipped_deleted = 0
    active_count = 0
    phage_meta: Dict[str, Dict[str, str]] = {}
    host_meta: Dict[str, Dict[str, str]] = {}
    buckets: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}

    for row in assays:
        if _clean_text(row.get("deleted_at")):
            skipped_deleted += 1
            continue

        phage_code = _normalize_sample_code(row.get("phage_code"))
        phage_sample_id = _clean_text(row.get("phage_sample_id"))
        phage_name = _clean_text(row.get("phage_name"))
        phage_key = phage_code or phage_sample_id or phage_name

        host_code = _normalize_sample_code(row.get("host_strain_code"))
        host_name = _clean_text(row.get("host_name"))
        host_strain_id = _clean_text(row.get("host_strain_id"))
        host_species = _clean_text(row.get("host_species"))
        host_key = host_code or host_name or host_strain_id

        if not phage_key or not host_key:
            continue

        active_count += 1
        if phage_key not in phage_meta:
            phage_meta[phage_key] = {
                "phage_key": phage_key,
                "phage_code": phage_code,
                "phage_sample_id": phage_sample_id,
                "phage_name": phage_name or phage_key,
            }
        if host_key not in host_meta:
            host_meta[host_key] = {
                "host_key": host_key,
                "host_strain_code": host_code,
                "host_strain_id": host_strain_id,
                "host_name": host_name or host_key,
                "host_species": host_species,
            }

        buckets.setdefault((phage_key, host_key), []).append(row)

    sorted_phage_keys = sorted(phage_meta.keys())
    sorted_host_keys = sorted(host_meta.keys())
    phage_idx_map = {k: idx for idx, k in enumerate(sorted_phage_keys)}
    host_idx_map = {k: idx for idx, k in enumerate(sorted_host_keys)}

    sparse_cells: Dict[str, Dict[str, Any]] = {}
    by_row: Dict[str, Dict[str, Dict[str, Any]]] = {pk: {} for pk in sorted_phage_keys}
    matrix_2d: List[List[Optional[Dict[str, Any]]]] = [
        [None for _ in sorted_host_keys] for _ in sorted_phage_keys
    ]

    phage_positive_counts: Dict[str, int] = {pk: 0 for pk in sorted_phage_keys}
    phage_tested_counts: Dict[str, int] = {pk: 0 for pk in sorted_phage_keys}
    host_positive_counts: Dict[str, int] = {hk: 0 for hk in sorted_host_keys}
    host_tested_counts: Dict[str, int] = {hk: 0 for hk in sorted_host_keys}
    positive_pairs = 0

    for (pk, hk), bucket in buckets.items():
        r_idx = phage_idx_map[pk]
        c_idx = host_idx_map[hk]
        cell = _aggregate_pair_bucket(pk, hk, bucket)
        cell["row_index"] = r_idx
        cell["col_index"] = c_idx

        sparse_cells[f"{pk}::{hk}"] = cell
        by_row[pk][hk] = cell
        matrix_2d[r_idx][c_idx] = cell

        phage_tested_counts[pk] += 1
        host_tested_counts[hk] += 1
        if cell["is_positive"]:
            positive_pairs += 1
            phage_positive_counts[pk] += 1
            host_positive_counts[hk] += 1

    phages = [
        {
            **phage_meta[pk],
            "row_index": phage_idx_map[pk],
            "tested_host_count": phage_tested_counts[pk],
            "positive_host_count": phage_positive_counts[pk],
        }
        for pk in sorted_phage_keys
    ]
    hosts = [
        {
            **host_meta[hk],
            "col_index": host_idx_map[hk],
            "tested_phage_count": host_tested_counts[hk],
            "positive_phage_count": host_positive_counts[hk],
        }
        for hk in sorted_host_keys
    ]

    total_pairs = len(buckets)
    positive_rate = round(positive_pairs / total_pairs, 4) if total_pairs > 0 else 0.0

    return {
        "phages": phages,
        "hosts": hosts,
        "cells": {
            "sparse": sparse_cells,
            "matrix": matrix_2d,
            "by_row": by_row,
        },
        "stats": {
            "total_assays": active_count,
            "skipped_deleted": skipped_deleted,
            "phage_count": len(phages),
            "host_count": len(hosts),
            "total_pairs": total_pairs,
            "positive_pairs": positive_pairs,
            "positive_rate": positive_rate,
        },
    }


__all__ = [
    "SPOT_GRADE_TO_SCORE",
    "aggregate_phage_host_matrix",
    "normalize_sheet_row",
    "reconcile_sheet_rows_with_db",
    "validate_writeback_plan",
]
