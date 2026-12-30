# -*- coding: utf-8 -*-
"""
腾讯文档在线表格双向防覆盖核心模块 (`sync_conflict_guard.py`)。

职责：
- 统一提取菌株/噬菌体台账的标准表头基线快照 (`baselineFields`)；
- 提供推送侧字段级三方比对（区分「仅本地变更」「仅远端变更」「双向冲突」「无基线远端非空」）；
- 提供拉取侧字段级三方安全合并 (`safe_merge`) 与未推送修改保护判定；
- 提供配型谱本地未推送判定与远端冲突代表性差异样本摘要。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .preservation_allocator import is_phage_genus_code

_OPTIONAL_20TH_HEADER = "市面产品裂解测试（XXX产品+可裂解/不裂解）"

_TITER_HEADERS = frozenset(
    {"入库效价", "登记效价", "最高扩增效价", "最高效价", "storageTiter", "maxTiter"}
)
_TEMPERATURE_HEADERS = frozenset({"最适培养温度", "最适扩增温度", "growthTemp"})
_DATE_HEADERS = frozenset({"入库时间", "采集日期", "日期"})
_CASE_INSENSITIVE_HEADERS = frozenset({"保存位置"})

_LIFESTYLE_CANONICAL: Dict[str, str] = {
    "lytic": "烈性",
    "virulent": "烈性",
    "烈性": "烈性",
    "temperate": "溶原",
    "lysogenic": "溶原",
    "溶原": "溶原",
    "温和": "溶原",
    "uncertain": "未知",
    "unknown": "未知",
    "未知": "未知",
}

# 标准表头对应的 metadata 主键与备选别名（不包含复合映射列，复合列单独处理）
_SIMPLE_META_HEADERS: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("毒力基因", "virulenceGenes", ("virulence_genes",)),
    ("选择性平板1菌落特征", "selectivePlate1", ("selective_plate_1",)),
    ("选择性平板2菌落特征", "selectivePlate2", ("selective_plate_2",)),
    ("氧化酶实验", "oxidaseTest", ("oxidase_test",)),
    ("触媒实验", "catalaseTest", ("catalase_test",)),
    ("是否验证", "isVerified", ("is_verified", "is_verified_flag")),
    ("是否测序", "isSequenced", ("is_sequenced", "is_sequenced_flag")),
    ("是否为扩增宿主", "isAmplificationHost", ("is_amplification_host",)),
    ("能否被裂解", "canBeLysed", ("can_be_lysed",)),
    ("裂解phage编号", "lyticPhageIds", ("lytic_phage_ids",)),
    (_OPTIONAL_20TH_HEADER, "commercialProductLysisTest", ("commercial_product_lysis_test",)),
    ("初始宿主菌编号", "initialHostCode", ("initial_host_code",)),
    ("最高扩增效价", "maxTiter", ("max_titer",)),
    ("入库效价", "storageTiter", ("storage_titer", "stockTiter", "stock_titer", "titer", "potency")),
    ("最适培养基条件", "optimalMedium", ("optimal_medium",)),
    ("生活习性", "lifestyle", ()),
    ("是否有解聚环", "hasDepolymeraseHalo", ("has_depolymerase_halo",)),
    ("是否为基础方", "isBaseFormula", ("is_base_formula",)),
)

_BACTERIA_BASELINE_HEADERS: Tuple[str, ...] = (
    "标识",
    "种名",
    "保存位置",
    "入库时间",
    "菌株来源",
    "宿主样本",
    "毒力基因",
    "最适培养温度",
    "选择性平板1菌落特征",
    "选择性平板2菌落特征",
    "氧化酶实验",
    "触媒实验",
    "是否验证",
    "是否测序",
    "是否为扩增宿主",
    "原编号（其他来源需填）",
    "能否被裂解",
    "裂解phage编号",
    _OPTIONAL_20TH_HEADER,
)

_PHAGE_BASELINE_HEADERS: Tuple[str, ...] = (
    "标识",
    "保存位置",
    "入库时间",
    "种名",
    "毒株来源",
    "噬菌体原始编号",
    "初始宿主菌编号",
    "最适宿主菌编号",
    "最适扩增温度",
    "最高扩增效价",
    "入库效价",
    "最适培养基条件",
    "生活习性",
    "是否验证",
    "是否测序",
    "是否有解聚环",
    "是否为基础方",
    "原编号（其他来源需填）",
)


def parse_meta_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return dict(loaded)
        except json.JSONDecodeError:
            return {}
    return {}


def _row_get(row: Any, key: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(key)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return None


def _meta_first(meta: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        val = meta.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _parse_num(text: str) -> Optional[Decimal]:
    cleaned = (
        str(text or "")
        .strip()
        .replace(",", "")
        .replace(" ", "")
        .replace("℃", "")
        .replace("°C", "")
        .replace("°c", "")
    )
    cleaned = re.sub(r"(?i)(pfu/ml|pfu/cell|pfu|tcid50/ml)\s*$", "", cleaned).strip()
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _parse_date(text: str) -> Optional[datetime]:
    raw = str(text or "").strip()
    if not raw:
        return None
    match = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", raw)
    if match is None:
        match = re.match(r"^(\d{4})年(\d{1,2})月(\d{1,2})日", raw)
    if match:
        try:
            return datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        try:
            serial = float(raw)
        except ValueError:
            return None
        if 20000 <= serial <= 80000:
            return datetime(1899, 12, 30) + timedelta(days=serial)
    return None


def values_equivalent(header: str, val_a: Any, val_b: Any) -> bool:
    """语义等价比对：兼容日期、温度、效价与生活习性的等价表示，避免误报冲突。"""
    a = str("" if val_a is None else val_a).strip()
    b = str("" if val_b is None else val_b).strip()
    if a == b:
        return True
    if header == "生活习性":
        ca = _LIFESTYLE_CANONICAL.get(a.lower(), _LIFESTYLE_CANONICAL.get(a, a))
        cb = _LIFESTYLE_CANONICAL.get(b.lower(), _LIFESTYLE_CANONICAL.get(b, b))
        return ca == cb
    if header in _DATE_HEADERS:
        da = _parse_date(a)
        db = _parse_date(b)
        return da is not None and db is not None and da.date() == db.date()
    if header in _TITER_HEADERS or header in _TEMPERATURE_HEADERS:
        na = _parse_num(a)
        nb = _parse_num(b)
        if na is None or nb is None:
            return False
        if na == nb:
            return True
        scale = max(abs(na), abs(nb), Decimal(1))
        return abs(na - nb) <= scale * Decimal("1e-9")
    if header in _CASE_INSENSITIVE_HEADERS:
        return a.upper() == b.upper()
    return False


def is_phage_strain_row(row: Any, meta: Optional[Mapping[str, Any]] = None) -> bool:
    sample_type = str(_row_get(row, "sample_type") or "").strip().lower()
    genus = str(_row_get(row, "code_genus") or "").strip().upper()
    if sample_type in {"phage", "bacteriophage", "噬菌体"}:
        return True
    if is_phage_genus_code(genus):
        return True
    if meta:
        g_meta = str(meta.get("genusCode") or "").strip().upper()
        if is_phage_genus_code(g_meta):
            return True
    return False


def extract_strain_baseline_fields(
    row: Any,
    *,
    is_phage: Optional[bool] = None,
) -> Dict[str, str]:
    """将本地 records 行或归一化远端行提取为标准在线表头字段字典（键名与表头完全一致）。"""
    meta = parse_meta_dict(_row_get(row, "metadata"))
    phage = is_phage if is_phage is not None else is_phage_strain_row(row, meta)
    headers = _PHAGE_BASELINE_HEADERS if phage else _BACTERIA_BASELINE_HEADERS

    source_flag = _meta_first(meta, "sourceFlag", "source_flag") or str(_row_get(row, "code_source") or "").strip()
    species_text = _meta_first(meta, "speciesCn", "species_cn") or str(_row_get(row, "species") or "").strip()
    position_text = str(_row_get(row, "position") or "").strip()
    storage_date = _meta_first(meta, "storageDate", "storage_date") or str(_row_get(row, "collection_date") or "").strip()
    origin_text = (
        _meta_first(meta, "rawOrigin", "raw_origin")
        or str(_row_get(row, "country") or _row_get(row, "source") or "").strip()
    )
    growth_temp = _meta_first(meta, "growthTemp", "growth_temp")
    orig_code = _meta_first(meta, "originalCode", "original_code") or (
        "" if phage else str(_row_get(row, "strain") or "").strip()
    )

    fields: Dict[str, str] = {h: "" for h in headers}
    fields["标识"] = source_flag
    fields["种名"] = species_text
    fields["保存位置"] = position_text
    fields["入库时间"] = storage_date
    fields["原编号（其他来源需填）"] = orig_code

    if phage:
        fields["毒株来源"] = origin_text
        fields["最适扩增温度"] = growth_temp
        fields["噬菌体原始编号"] = _meta_first(meta, "phageOriginalCode", "phage_original_code") or str(
            _row_get(row, "strain") or ""
        ).strip()
        fields["最适宿主菌编号"] = _meta_first(
            meta, "optimalHostCode", "optimal_host_code", "hostStrain", "host_strain"
        ) or str(_row_get(row, "host") or "").strip()
    else:
        fields["菌株来源"] = origin_text
        fields["最适培养温度"] = growth_temp
        fields["宿主样本"] = _meta_first(
            meta, "hostSample", "host_sample", "hostStrain", "host_strain"
        ) or str(_row_get(row, "host") or "").strip()

    for header, primary_key, aliases in _SIMPLE_META_HEADERS:
        if header not in fields:
            continue
        val = _meta_first(meta, primary_key, *aliases)
        if header == "生活习性" and val:
            val = _LIFESTYLE_CANONICAL.get(val.lower(), _LIFESTYLE_CANONICAL.get(val, val))
        fields[header] = val
    return fields


def read_baseline_fields_from_meta(meta_raw: Any) -> Optional[Dict[str, str]]:
    meta = parse_meta_dict(meta_raw)
    remote_sync = meta.get("remoteSync")
    if not isinstance(remote_sync, dict):
        return None
    raw_bf = remote_sync.get("baselineFields")
    if not isinstance(raw_bf, dict) or not raw_bf:
        return None
    return {str(k): ("" if v is None else str(v).strip()) for k, v in raw_bf.items()}


def evaluate_three_way_strain_push(
    *,
    sample_code: str,
    sheet_name: str,
    excel_row: int,
    col_specs: Sequence[Tuple[int, str, str]],
    remote_row: Sequence[Any],
    baseline_fields: Optional[Mapping[str, str]],
) -> Dict[str, Any]:
    """对单条台账的待推送字段执行三方比对，拆分为安全推送、双向冲突与远端更新跳过三类。"""
    safe_updates: List[Tuple[int, str, str]] = []
    conflict_updates: List[Tuple[int, str, str]] = []
    conflicts: List[Dict[str, Any]] = []
    remote_newer_skipped: List[Dict[str, Any]] = []

    for col_idx, header, local_val in col_specs:
        remote_val = str(remote_row[col_idx]).strip() if col_idx < len(remote_row) else ""
        if values_equivalent(header, local_val, remote_val):
            continue

        has_baseline = baseline_fields is not None and header in baseline_fields
        if has_baseline and baseline_fields is not None:
            base_val = str(baseline_fields.get(header) or "").strip()
            local_same_as_base = values_equivalent(header, local_val, base_val)
            remote_same_as_base = values_equivalent(header, remote_val, base_val)

            if local_same_as_base and not remote_same_as_base:
                remote_newer_skipped.append(
                    {
                        "sample_code": sample_code,
                        "sheet_name": sheet_name,
                        "excel_row": excel_row,
                        "field": header,
                        "baseline": base_val,
                        "local": local_val,
                        "remote": remote_val,
                        "reason": "remote_newer",
                    }
                )
                continue

            if remote_same_as_base and not local_same_as_base:
                safe_updates.append((col_idx, header, local_val))
                continue

            conflict_updates.append((col_idx, header, local_val))
            conflicts.append(
                {
                    "sample_code": sample_code,
                    "sheet_name": sheet_name,
                    "excel_row": excel_row,
                    "field": header,
                    "baseline": base_val,
                    "local": local_val,
                    "remote": remote_val,
                    "reason": "both_modified",
                }
            )
            continue

        # 无基线老记录：远端为空允许补填，远端已有不同非空值必须拦截确认
        if remote_val == "":
            safe_updates.append((col_idx, header, local_val))
        else:
            conflict_updates.append((col_idx, header, local_val))
            conflicts.append(
                {
                    "sample_code": sample_code,
                    "sheet_name": sheet_name,
                    "excel_row": excel_row,
                    "field": header,
                    "baseline": "",
                    "local": local_val,
                    "remote": remote_val,
                    "reason": "no_baseline_remote_nonempty",
                }
            )

    return {
        "safe_updates": safe_updates,
        "conflict_updates": conflict_updates,
        "conflicts": conflicts,
        "remote_newer_skipped": remote_newer_skipped,
    }


def _apply_header_from_incoming(
    header: str,
    incoming_row: Mapping[str, Any],
    incoming_meta: Mapping[str, Any],
    merged_scalars: Dict[str, Any],
    merged_meta: Dict[str, Any],
    *,
    is_phage: bool,
    has_physical_freezer: bool,
) -> None:
    """将远端归一化行中指定表头对应的业务列与 metadata 精准写入合并目标。"""
    if header == "标识":
        merged_scalars["code_source"] = incoming_row.get("code_source")
        _set_or_pop(merged_meta, "sourceFlag", incoming_meta.get("sourceFlag"))
        _set_or_pop(merged_meta, "sourceFlagLabel", incoming_meta.get("sourceFlagLabel"))
        return
    if header == "种名":
        merged_scalars["species"] = incoming_row.get("species")
        merged_scalars["name"] = incoming_row.get("name") or merged_scalars.get("name")
        _set_or_pop(merged_meta, "speciesCn", incoming_meta.get("speciesCn"))
        return
    if header == "保存位置":
        merged_scalars["position"] = incoming_row.get("position")
        if not has_physical_freezer:
            merged_scalars["box_id"] = incoming_row.get("box_id")
        for lk in ("rawLocation", "boxCode", "slotRange"):
            _set_or_pop(merged_meta, lk, incoming_meta.get(lk))
        return
    if header == "入库时间":
        merged_scalars["collection_date"] = incoming_row.get("collection_date")
        _set_or_pop(merged_meta, "storageDate", incoming_meta.get("storageDate"))
        return
    if header in {"菌株来源", "毒株来源"}:
        merged_scalars["country"] = incoming_row.get("country")
        merged_scalars["source"] = incoming_row.get("source")
        _set_or_pop(merged_meta, "rawOrigin", incoming_meta.get("rawOrigin"))
        _set_or_pop(merged_meta, "sourceChannel", incoming_meta.get("sourceChannel"))
        return
    if header == "宿主样本":
        merged_scalars["host"] = incoming_row.get("host")
        _set_or_pop(merged_meta, "hostSample", incoming_meta.get("hostSample"))
        return
    if header == "最适宿主菌编号":
        merged_scalars["host"] = incoming_row.get("host")
        _set_or_pop(merged_meta, "optimalHostCode", incoming_meta.get("optimalHostCode"))
        _set_or_pop(merged_meta, "hostStrain", incoming_meta.get("hostStrain"))
        return
    if header in {"最适培养温度", "最适扩增温度"}:
        _set_or_pop(merged_meta, "growthTemp", incoming_meta.get("growthTemp"))
        return
    if header == "噬菌体原始编号":
        merged_scalars["strain"] = incoming_row.get("strain")
        _set_or_pop(merged_meta, "phageOriginalCode", incoming_meta.get("phageOriginalCode"))
        return
    if header == "原编号（其他来源需填）":
        if not is_phage:
            merged_scalars["strain"] = incoming_row.get("strain")
        _set_or_pop(merged_meta, "originalCode", incoming_meta.get("originalCode"))
        return

    for h_name, primary_key, _aliases in _SIMPLE_META_HEADERS:
        if h_name == header:
            _set_or_pop(merged_meta, primary_key, incoming_meta.get(primary_key))
            return


def _set_or_pop(target: Dict[str, Any], key: str, value: Any) -> None:
    if value in (None, ""):
        target.pop(key, None)
    else:
        target[key] = value


def merge_three_way_strain_pull(
    *,
    existing_row: Any,
    incoming_row: Mapping[str, Any],
    baseline_fields: Optional[Mapping[str, str]],
) -> Dict[str, Any]:
    """
    拉取台账时的字段级三方安全合并：
    - 仅远端变更：采纳远端并更新基线；
    - 仅本地变更：保留本地值并维持旧基线（待推送）；
    - 双向变更同一列：保留本地值并输出冲突明细，不静默覆盖。
    """
    existing_meta = parse_meta_dict(_row_get(existing_row, "metadata"))
    incoming_meta = parse_meta_dict(incoming_row.get("metadata"))
    is_phage = is_phage_strain_row(existing_row, existing_meta) or is_phage_strain_row(
        incoming_row, incoming_meta
    )
    local_fields = extract_strain_baseline_fields(existing_row, is_phage=is_phage)
    remote_fields = extract_strain_baseline_fields(incoming_row, is_phage=is_phage)
    has_physical_freezer = bool(str(_row_get(existing_row, "freezer_id") or "").strip())
    sample_code = str(
        _row_get(existing_row, "sample_code") or incoming_row.get("sample_code") or _row_get(existing_row, "name") or ""
    ).strip()

    merged_scalars: Dict[str, Any] = {
        "name": _row_get(existing_row, "name"),
        "species": _row_get(existing_row, "species"),
        "strain": _row_get(existing_row, "strain"),
        "sample_type": _row_get(existing_row, "sample_type") or incoming_row.get("sample_type"),
        "sequence_type": incoming_row.get("sequence_type"),
        "host": _row_get(existing_row, "host"),
        "source": _row_get(existing_row, "source"),
        "accession": incoming_row.get("accession") or _row_get(existing_row, "accession"),
        "collection_date": _row_get(existing_row, "collection_date"),
        "country": _row_get(existing_row, "country"),
        "sequence": incoming_row.get("sequence"),
        "box_id": _row_get(existing_row, "box_id"),
        "position": _row_get(existing_row, "position"),
        "sample_code": incoming_row.get("sample_code") or _row_get(existing_row, "sample_code"),
        "code_source": _row_get(existing_row, "code_source"),
        "code_category": incoming_row.get("code_category") or _row_get(existing_row, "code_category"),
        "code_genus": incoming_row.get("code_genus") or _row_get(existing_row, "code_genus"),
        "code_serial": incoming_row.get("code_serial")
        if incoming_row.get("code_serial") is not None
        else _row_get(existing_row, "code_serial"),
    }
    merged_meta = dict(existing_meta)
    for aux_key in ("sourceSheet", "genusCode", "genusName"):
        if incoming_meta.get(aux_key):
            merged_meta[aux_key] = incoming_meta[aux_key]

    new_baseline: Dict[str, str] = dict(baseline_fields or {})
    updated_fields: List[str] = []
    preserved_local_fields: List[str] = []
    conflicts: List[Dict[str, Any]] = []

    for header, remote_val in remote_fields.items():
        local_val = local_fields.get(header, "")
        if values_equivalent(header, local_val, remote_val):
            new_baseline[header] = remote_val
            continue

        has_base = baseline_fields is not None and header in baseline_fields
        if has_base and baseline_fields is not None:
            base_val = str(baseline_fields.get(header) or "").strip()
            local_same = values_equivalent(header, local_val, base_val)
            remote_same = values_equivalent(header, remote_val, base_val)
            if local_same and not remote_same:
                _apply_header_from_incoming(
                    header,
                    incoming_row,
                    incoming_meta,
                    merged_scalars,
                    merged_meta,
                    is_phage=is_phage,
                    has_physical_freezer=has_physical_freezer,
                )
                new_baseline[header] = remote_val
                updated_fields.append(header)
            elif remote_same and not local_same:
                new_baseline[header] = base_val
                preserved_local_fields.append(header)
            else:
                new_baseline[header] = base_val
                conflicts.append(
                    {
                        "sample_code": sample_code,
                        "field": header,
                        "baseline": base_val,
                        "local": local_val,
                        "remote": remote_val,
                        "reason": "both_modified",
                    }
                )
            continue

        # 无基线老记录：远端补填本地空值；本地已有值时保护本地，两边均非空且不等则报告冲突
        if local_val == "" and remote_val != "":
            _apply_header_from_incoming(
                header,
                incoming_row,
                incoming_meta,
                merged_scalars,
                merged_meta,
                is_phage=is_phage,
                has_physical_freezer=has_physical_freezer,
            )
            new_baseline[header] = remote_val
            updated_fields.append(header)
        elif remote_val == "" and local_val != "":
            new_baseline[header] = ""
            preserved_local_fields.append(header)
        else:
            conflicts.append(
                {
                    "sample_code": sample_code,
                    "field": header,
                    "baseline": "",
                    "local": local_val,
                    "remote": remote_val,
                    "reason": "no_baseline_diff",
                }
            )

    return {
        "merged_scalars": merged_scalars,
        "merged_meta": merged_meta,
        "new_baseline": new_baseline,
        "updated_fields": updated_fields,
        "preserved_local_fields": preserved_local_fields,
        "conflicts": conflicts,
    }


def has_unsynced_local_strain_changes(
    existing_row: Any,
    baseline_fields: Optional[Mapping[str, str]] = None,
) -> bool:
    """判断本地台账相对上次同步基线是否存在未推送修改（用于远端删行时保护本地新改记录）。"""
    meta = parse_meta_dict(_row_get(existing_row, "metadata"))
    effective_base = baseline_fields if baseline_fields is not None else read_baseline_fields_from_meta(meta)
    if not effective_base:
        return False
    local_fields = extract_strain_baseline_fields(existing_row)
    for header, base_val in effective_base.items():
        local_val = local_fields.get(header, "")
        if not values_equivalent(header, local_val, base_val):
            return True
    return False


def _parse_iso_ts(raw: Any) -> Optional[datetime]:
    if not raw or not str(raw).strip():
        return None
    text = str(raw).strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_local_assay_dirty(existing_row: Any) -> bool:
    """判断本地配型测定记录是否存在未推送修改（从未同步或 updated_at 晚于 synced_at）。"""
    synced_raw = _row_get(existing_row, "synced_at")
    updated_raw = _row_get(existing_row, "updated_at")
    if not synced_raw or not str(synced_raw).strip():
        return True
    synced_dt = _parse_iso_ts(synced_raw)
    updated_dt = _parse_iso_ts(updated_raw)
    if synced_dt is None:
        return True
    if updated_dt is None:
        return False
    return (updated_dt - synced_dt).total_seconds() > 1.0


def build_matching_conflict_samples(
    remote_rows: Sequence[Mapping[str, Any]],
    local_rows: Sequence[Mapping[str, Any]],
    *,
    limit: int = 15,
) -> Dict[str, Any]:
    """比对远端与本地配型集合，生成差异统计与前 N 条代表性配对冲突明细。"""

    def _pair_map(rows: Sequence[Mapping[str, Any]]) -> Dict[Tuple[str, str], Mapping[str, Any]]:
        out: Dict[Tuple[str, str], Mapping[str, Any]] = {}
        for row in rows:
            p = str(row.get("phage_code") or row.get("phage_name") or "").strip()
            h = str(row.get("host_code") or row.get("host_name") or "").strip()
            if not p or not h:
                continue
            out[(p.lower(), h.lower())] = row
        return out

    remote_map = _pair_map(remote_rows)
    local_map = _pair_map(local_rows)
    all_keys = sorted(set(remote_map.keys()) | set(local_map.keys()))

    remote_only_count = 0
    local_only_count = 0
    value_diff_count = 0
    samples: List[Dict[str, Any]] = []

    for key in all_keys:
        r_row = remote_map.get(key)
        l_row = local_map.get(key)
        if r_row is not None and l_row is None:
            remote_only_count += 1
            if len(samples) < limit:
                samples.append(
                    {
                        "kind": "remote_only",
                        "phage_name": str(r_row.get("phage_code") or r_row.get("phage_name") or ""),
                        "host_name": str(r_row.get("host_code") or r_row.get("host_name") or ""),
                        "remote_grade": str(r_row.get("spot_grade") or ""),
                        "remote_score": r_row.get("lysis_score"),
                        "local_grade": "",
                        "local_score": None,
                    }
                )
            continue
        if l_row is not None and r_row is None:
            local_only_count += 1
            if len(samples) < limit:
                samples.append(
                    {
                        "kind": "local_only",
                        "phage_name": str(l_row.get("phage_code") or l_row.get("phage_name") or ""),
                        "host_name": str(l_row.get("host_code") or l_row.get("host_name") or ""),
                        "remote_grade": "",
                        "remote_score": None,
                        "local_grade": str(l_row.get("spot_grade") or ""),
                        "local_score": l_row.get("lysis_score"),
                    }
                )
            continue
        assert r_row is not None and l_row is not None
        r_grade = str(r_row.get("spot_grade") or "").strip()
        l_grade = str(l_row.get("spot_grade") or "").strip()
        r_score = r_row.get("lysis_score")
        l_score = l_row.get("lysis_score")
        if r_grade != l_grade or r_score != l_score:
            value_diff_count += 1
            if len(samples) < limit:
                samples.append(
                    {
                        "kind": "value_diff",
                        "phage_name": str(l_row.get("phage_code") or l_row.get("phage_name") or ""),
                        "host_name": str(l_row.get("host_code") or l_row.get("host_name") or ""),
                        "remote_grade": r_grade,
                        "remote_score": r_score,
                        "local_grade": l_grade,
                        "local_score": l_score,
                    }
                )

    return {
        "remote_only_count": remote_only_count,
        "local_only_count": local_only_count,
        "value_diff_count": value_diff_count,
        "conflict_samples": samples,
    }
