# -*- coding: utf-8 -*-
"""
远程共享表格写回抽象接口与腾讯文档结构化直写器。

核心安全与主从设计：
1. 写前严格执行实验室编码与 20 列格式规范校验；
2. 放弃易受视口/剪贴板干扰的 UI 模拟输入，改用 `TencentDocsSheetDBSession` 实时直读网格并精准对齐
   预铺空行（或末尾顺延行）；
3. 支持 `allowed_sheet_names` 写保护白名单及 `sheet_name_overrides`（供沙盒副本表安全验证）；
4. 写入前后双重判空防覆写，写入后等待云端自动保存并可选执行跨会话导出回读与字段逐项校验。
"""
from __future__ import annotations

import inspect
import logging
import re
import time
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, Field

from .connectors.base import SheetMeta, TabularDataset
from .connectors.tencent_docs_browser import TencentDocsBrowserConnector
from .freezer_binding import extract_logical_box_code, parse_tube_slot_labels
from .preservation_allocator import (
    STANDARD_PHAGE_PRESERVATION_HEADERS,
    STANDARD_PRESERVATION_HEADERS,
    build_standard_row_values,
    is_phage_genus_code,
    validate_preservation_field_updates,
    validate_preservation_items_format,
)
from .sync_conflict_guard import evaluate_three_way_strain_push
from .tencent_docs_sheet_db import CellUpdate, TencentDocsSheetDBSession

logger = logging.getLogger(__name__)

_GENUS_CODE_RE = re.compile(r"^([A-Z]{4}|ZJ)$")
_IDEMPOTENT_SKIP_MARKER = "__IDEMPOTENT_SKIP__"
_OPTIONAL_20TH_HEADER = "市面产品裂解测试（XXX产品+可裂解/不裂解）"
_UPDATE_FIELD_TO_HEADER: Dict[str, str] = {
    "标识": "标识",
    "source_flag": "标识",
    "种名": "种名",
    "species": "种名",
    "species_cn": "种名",
    "保存位置": "保存位置",
    "position": "保存位置",
    "入库时间": "入库时间",
    "storage_date": "入库时间",
    "collection_date": "入库时间",
    "菌株来源": "菌株来源",
    "source": "菌株来源",
    "country": "菌株来源",
    "宿主样本": "宿主样本",
    "host": "宿主样本",
    "host_sample": "宿主样本",
    "hostSample": "宿主样本",
    "毒力基因": "毒力基因",
    "virulence_genes": "毒力基因",
    "virulenceGenes": "毒力基因",
    "最适培养温度": "最适培养温度",
    "growth_temp": "最适培养温度",
    "growthTemp": "最适培养温度",
    "选择性平板1菌落特征": "选择性平板1菌落特征",
    "selective_plate1": "选择性平板1菌落特征",
    "selectivePlate1": "选择性平板1菌落特征",
    "选择性平板2菌落特征": "选择性平板2菌落特征",
    "selective_plate2": "选择性平板2菌落特征",
    "selectivePlate2": "选择性平板2菌落特征",
    "氧化酶实验": "氧化酶实验",
    "oxidase_test": "氧化酶实验",
    "oxidaseTest": "氧化酶实验",
    "触媒实验": "触媒实验",
    "catalase_test": "触媒实验",
    "catalaseTest": "触媒实验",
    "是否验证": "是否验证",
    "is_verified": "是否验证",
    "isVerified": "是否验证",
    "是否测序": "是否测序",
    "is_sequenced": "是否测序",
    "isSequenced": "是否测序",
    "是否为扩增宿主": "是否为扩增宿主",
    "is_amplification_host": "是否为扩增宿主",
    "isAmplificationHost": "是否为扩增宿主",
    "原编号（其他来源需填）": "原编号（其他来源需填）",
    "original_code": "原编号（其他来源需填）",
    "originalCode": "原编号（其他来源需填）",
    "能否被裂解": "能否被裂解",
    "can_be_lysed": "能否被裂解",
    "canBeLysed": "能否被裂解",
    "裂解phage编号": "裂解phage编号",
    "lytic_phage_ids": "裂解phage编号",
    "lyticPhageIds": "裂解phage编号",
    _OPTIONAL_20TH_HEADER: _OPTIONAL_20TH_HEADER,
    "commercial_product_lysis_test": _OPTIONAL_20TH_HEADER,
    "commercialProductLysisTest": _OPTIONAL_20TH_HEADER,
    "毒株来源": "毒株来源",
    "噬菌体原始编号": "噬菌体原始编号",
    "phage_original_code": "噬菌体原始编号",
    "phageOriginalCode": "噬菌体原始编号",
    "初始宿主菌编号": "初始宿主菌编号",
    "initial_host_code": "初始宿主菌编号",
    "initialHostCode": "初始宿主菌编号",
    "最适宿主菌编号": "最适宿主菌编号",
    "optimal_host_code": "最适宿主菌编号",
    "optimalHostCode": "最适宿主菌编号",
    "最适扩增温度": "最适扩增温度",
    "最高扩增效价": "最高扩增效价",
    "max_titer": "最高扩增效价",
    "maxTiter": "最高扩增效价",
    "入库效价": "入库效价",
    "登记效价": "入库效价",
    "storage_titer": "入库效价",
    "storageTiter": "入库效价",
    "stock_titer": "入库效价",
    "titer": "入库效价",
    "最适培养基条件": "最适培养基条件",
    "optimal_medium": "最适培养基条件",
    "optimalMedium": "最适培养基条件",
    "生活习性": "生活习性",
    "lifestyle": "生活习性",
    "是否有解聚环": "是否有解聚环",
    "has_depolymerase_halo": "是否有解聚环",
    "hasDepolymeraseHalo": "是否有解聚环",
    "是否为基础方": "是否为基础方",
    "is_base_formula": "是否为基础方",
    "isBaseFormula": "是否为基础方",
}

_UPDATE_FIELD_FALLBACK_CANDIDATES: Dict[str, Tuple[str, ...]] = {
    "source": ("菌株来源", "毒株来源"),
    "country": ("菌株来源", "毒株来源"),
    "host": ("宿主样本", "最适宿主菌编号", "初始宿主菌编号"),
    "growth_temp": ("最适培养温度", "最适扩增温度"),
    "growthTemp": ("最适培养温度", "最适扩增温度"),
}

_LIFESTYLE_REMOTE_MAP: Dict[str, str] = {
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

_TITER_HEADERS: frozenset[str] = frozenset(
    {"入库效价", "登记效价", "最高扩增效价", "最高效价", "storageTiter", "maxTiter"}
)
_TEMPERATURE_HEADERS: frozenset[str] = frozenset(
    {"最适培养温度", "最适扩增温度", "growthTemp"}
)
_DATE_HEADERS: frozenset[str] = frozenset({"入库时间", "采集日期", "日期"})
_CASE_INSENSITIVE_HEADERS: frozenset[str] = frozenset({"保存位置"})


def _parse_verification_number(text: str) -> Optional[Decimal]:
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


def _parse_verification_date(text: str) -> Optional[datetime]:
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


def _values_match_after_roundtrip(header: str, expected: Any, got: Any) -> bool:
    """回读校验允许表格对数值与日期的等价显示格式，但要求语义值一致。"""
    exp = str("" if expected is None else expected).strip()
    actual = str("" if got is None else got).strip()
    if exp == actual:
        return True
    if header in _DATE_HEADERS:
        parsed_exp = _parse_verification_date(exp)
        parsed_got = _parse_verification_date(actual)
        return parsed_exp is not None and parsed_got is not None and parsed_exp.date() == parsed_got.date()
    if header in _TITER_HEADERS or header in _TEMPERATURE_HEADERS:
        num_exp = _parse_verification_number(exp)
        num_got = _parse_verification_number(actual)
        if num_exp is None or num_got is None:
            return False
        if num_exp == num_got:
            return True
        scale = max(abs(num_exp), abs(num_got), Decimal(1))
        return abs(num_exp - num_got) <= scale * Decimal("1e-9")
    if header in _CASE_INSENSITIVE_HEADERS:
        return exp.upper() == actual.upper()
    return False


def _normalize_update_values(updates: Dict[str, str]) -> Dict[str, str]:
    """将本地标准枚举转换为在线表格接受的中文文本。"""
    normalized = dict(updates)
    for raw_key in list(normalized.keys()):
        if str(raw_key).strip() in {"生活习性", "lifestyle"}:
            raw_val = str(normalized[raw_key] or "").strip()
            mapped = _LIFESTYLE_REMOTE_MAP.get(raw_val.lower(), _LIFESTYLE_REMOTE_MAP.get(raw_val))
            normalized[raw_key] = mapped or raw_val
    return normalized


class RemoteWriteResult(BaseModel):
    """远端写回结果契约。"""

    ok: bool
    verified: bool = False
    synced_codes: List[str] = Field(default_factory=list)
    failed_codes: List[str] = Field(default_factory=list)
    message: str = ""
    details: Dict[str, Any] = Field(default_factory=dict)


class RemoteSheetWriter(ABC):
    """远程共享表格写回抽象基类（预留浏览器直写与 OpenAPI V2 多实现）。"""

    @abstractmethod
    def write_strain_items(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        items: List[Dict[str, Any]],
        *,
        verify_after_write: bool = True,
    ) -> RemoteWriteResult:
        """将待保藏菌株记录写回远端共享文档并可选执行回读校验。"""

    def ensure_genus_sheet(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        *,
        genus_code: str,
        genus_cn: str,
        genus_latin: str = "",
        sheet_name: Optional[str] = None,
        include_20th_col: bool = True,
        register_in_summary: bool = True,
    ) -> Dict[str, Any]:
        """在远端共享文档确认或按 20 列标准模板新建属码分表。"""
        del (
            config,
            secrets,
            genus_code,
            genus_cn,
            genus_latin,
            sheet_name,
            include_20th_col,
            register_in_summary,
        )
        return {
            "ok": False,
            "error_code": "not_supported",
            "message": "当前连接器暂不支持远程自动新建属分表。",
        }

    def update_strain_fields_remote(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        *,
        sheet_name: str,
        sample_code: str,
        updates: Dict[str, str],
        expected_excel_row: Optional[int] = None,
    ) -> RemoteWriteResult:
        """按菌株编号及期望行号精准更新远端非主键业务字段。"""
        del config, secrets, sheet_name, updates, expected_excel_row
        return RemoteWriteResult(
            ok=False,
            failed_codes=[sample_code],
            message="当前连接器暂不支持远程单字段回写。",
            details={"error_code": "not_supported"},
        )

    def clear_strain_rows_remote(
        self,
        config: Dict[str, Any],
        items: Sequence[Dict[str, Any]],
        *,
        scoped_sheets: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """按菌株编号精准清空远端工作表业务列（保留保存位置列，严禁物理删行）。"""
        del config, scoped_sheets
        if not items:
            return {
                "cleared_codes": [],
                "skipped_not_found": [],
                "failed": [],
                "verified": True,
            }
        failed = [
            {
                "sample_code": str(it.get("sample_code") or "").strip().upper(),
                "sheet_name": str(it.get("sheet_name") or it.get("code_genus") or "").strip(),
                "reason": "当前连接器暂不支持远程行清理。",
            }
            for it in items
        ]
        return {
            "cleared_codes": [],
            "skipped_not_found": [],
            "failed": failed,
            "verified": False,
        }


def _find_header_index(headers: List[str], candidates: Tuple[str, ...]) -> Optional[int]:
    lowered = {str(h).strip().lower(): i for i, h in enumerate(headers)}
    for cand in candidates:
        idx = lowered.get(cand.lower())
        if idx is not None:
            return idx
    return None


def _resolve_target_sheet_name(item: Dict[str, Any], overrides: Optional[Dict[str, str]]) -> str:
    base_name = str(item.get("sheet_name") or item.get("genus_code") or "杂菌").strip()
    if overrides and base_name in overrides:
        return overrides[base_name]
    return base_name


def _is_live_row_occupied(
    raw_row: List[Any],
    *,
    code_idx: Optional[int],
    flag_idx: Optional[int],
    name_idx: Optional[int],
    loc_idx: Optional[int],
) -> bool:
    """判断远端行是否已被实菌或示例行占用（仅预铺编号/位置而无任何业务列时视为空壳占位行）。"""
    if code_idx is not None and code_idx < len(raw_row):
        if str(raw_row[code_idx]).strip().startswith("示例"):
            return True
    if name_idx is not None and name_idx < len(raw_row):
        if str(raw_row[name_idx]).strip():
            return True
    if flag_idx is not None and flag_idx < len(raw_row):
        flag_val = str(raw_row[flag_idx]).strip()
        if flag_val and flag_val != "-":
            return True
    ignored = {i for i in (code_idx, flag_idx, loc_idx) if i is not None}
    for col_i, cell_val in enumerate(raw_row):
        if col_i in ignored:
            continue
        if str(cell_val).strip():
            return True
    return False


def _is_live_row_matching_item(
    raw_row: List[Any],
    *,
    flag_idx: Optional[int],
    name_idx: Optional[int],
    loc_idx: Optional[int],
    item: Dict[str, Any],
) -> bool:
    """判断远端同编号已占用行是否与待重试写入条目实质一致（供幂等重试跳过）。"""
    exp_pos = str(item.get("position") or "").strip().upper()
    exp_species = str(item.get("species_cn") or item.get("species") or "").strip()
    exp_flag = str(item.get("source_flag") or "-").strip() or "-"
    got_pos = str(raw_row[loc_idx]).strip().upper() if loc_idx is not None and loc_idx < len(raw_row) else ""
    got_species = str(raw_row[name_idx]).strip() if name_idx is not None and name_idx < len(raw_row) else ""
    got_flag = str(raw_row[flag_idx]).strip() if flag_idx is not None and flag_idx < len(raw_row) else ""
    if exp_pos and got_pos != exp_pos:
        return False
    if exp_species and got_species != exp_species:
        return False
    if exp_flag and got_flag != exp_flag:
        return False
    return True


def _is_cleared_grid_row_clean(
    row: Sequence[Any],
    *,
    loc_col_idx: Optional[int],
    total_cols: int,
) -> bool:
    """校验待清理行除保存位置列外的所有业务列是否已全部清空，封堵半行清理漏洞。"""
    limit = max(total_cols, len(row))
    for col_idx in range(limit):
        if loc_col_idx is not None and col_idx == loc_col_idx:
            continue
        val = str(row[col_idx]).strip() if col_idx < len(row) else ""
        if val:
            return False
    return True


def _has_overlapping_box_slots(pos_a: str, pos_b: str) -> bool:
    """判定两个位置文本是否落在同一冻存盒且孔位存在重叠。"""
    if not pos_a or not pos_b:
        return False
    if pos_a == pos_b:
        return True
    box_a = extract_logical_box_code(pos_a)
    box_b = extract_logical_box_code(pos_b)
    if not box_a or not box_b or box_a != box_b:
        return False
    slots_a = set(parse_tube_slot_labels(pos_a))
    slots_b = set(parse_tube_slot_labels(pos_b))
    return bool(slots_a and slots_b and (slots_a & slots_b))


def _scan_live_sheet_for_item(
    fmt_grid: List[List[Any]],
    headers: List[str],
    item: Dict[str, Any],
    target_sheet: str,
    reserved_rows: set[int],
    *,
    allow_idempotent_existing: bool = False,
) -> Tuple[Optional[int], Optional[str]]:
    code_idx = _find_header_index(headers, ("编号", "菌株编号", "sample_code"))
    flag_idx = _find_header_index(headers, ("标识", "flag"))
    name_idx = _find_header_index(headers, ("种名", "物种", "species", "name"))
    loc_idx = _find_header_index(headers, ("保存位置", "位置", "location"))

    target_pos = str(item.get("position") or "").strip().upper()
    sample_code = str(item.get("sample_code") or "").strip().upper()
    is_custom_layout = bool(item.get("custom_tube_layout")) or (
        item.get("tube_count") not in (None, "", 3)
    )
    matched_empty_row: Optional[int] = None
    last_filled_row = 1 if len(fmt_grid) > 1 else 0  # 默认跳过表头(0)与示例行(1)

    for row_idx in range(1, len(fmt_grid)):
        raw_row = fmt_grid[row_idx]
        code_val = str(raw_row[code_idx]).strip().upper() if code_idx is not None and code_idx < len(raw_row) else ""
        name_val = str(raw_row[name_idx]).strip() if name_idx is not None and name_idx < len(raw_row) else ""
        loc_val = str(raw_row[loc_idx]).strip().upper() if loc_idx is not None and loc_idx < len(raw_row) else ""
        occupied = _is_live_row_occupied(
            raw_row,
            code_idx=code_idx,
            flag_idx=flag_idx,
            name_idx=name_idx,
            loc_idx=loc_idx,
        )

        if sample_code and code_val == sample_code:
            if occupied:
                if allow_idempotent_existing and _is_live_row_matching_item(
                    raw_row, flag_idx=flag_idx, name_idx=name_idx, loc_idx=loc_idx, item=item
                ):
                    return row_idx, _IDEMPOTENT_SKIP_MARKER
                return None, f"远端分表「{target_sheet}」中已存在编号 {sample_code}，请先刷新查新避免重复。"
            if not is_custom_layout and loc_val and target_pos and loc_val != target_pos:
                return (
                    None,
                    f"分表「{target_sheet}」第 {row_idx + 1} 行已预铺编号 {sample_code}，"
                    f"但其位置 {loc_val} 与待写位置 {target_pos} 不一致，已安全中止防错位。",
                )
            if row_idx not in reserved_rows:
                matched_empty_row = row_idx
            continue

        if occupied:
            last_filled_row = row_idx
            if _has_overlapping_box_slots(loc_val, target_pos):
                return (
                    None,
                    f"分表「{target_sheet}」第 {row_idx + 1} 行 ({loc_val}) 与待写孔位 {target_pos} 重叠，已被「{code_val or name_val}」占用，已安全中止防覆写。",
                )
            continue

        if loc_val and _has_overlapping_box_slots(loc_val, target_pos) and row_idx not in reserved_rows:
            if code_val:
                if not is_custom_layout:
                    return (
                        None,
                        f"分表「{target_sheet}」第 {row_idx + 1} 行 ({loc_val}) 已预铺其他编号 {code_val}，已安全中止防错位。",
                    )
            elif matched_empty_row is None:
                matched_empty_row = row_idx

    if matched_empty_row is None:
        candidate = max(last_filled_row + 1, 2)
        while candidate in reserved_rows:
            candidate += 1
        matched_empty_row = candidate
    return matched_empty_row, None


def plan_live_sheet_write_targets(
    live_sheets: Dict[str, Dict[str, Any]],
    items: List[Dict[str, Any]],
    *,
    sheet_name_overrides: Optional[Dict[str, str]] = None,
    allow_idempotent_existing: bool = False,
    already_synced_out: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Dict[str, List[Tuple[Dict[str, Any], int, List[str]]]], List[str]]:
    """
    根据实时读取的远端网格确定每条菌株的 0-based 目标写入行号，并严防撞号与覆写。
    返回 `(plan_by_target_sheet, errors)`。
    """
    plan_by_sheet: Dict[str, List[Tuple[Dict[str, Any], int, List[str]]]] = {}
    errors: List[str] = []
    used_rows_by_sheet: Dict[str, set[int]] = {}

    for item in items:
        target_sheet = _resolve_target_sheet_name(item, sheet_name_overrides)
        live = live_sheets.get(target_sheet)
        if live is None:
            errors.append(
                f"远端文档未找到工作表「{target_sheet}」，请先在在线表格新建该分表后重试或使用复制 TSV 粘贴。"
            )
            continue

        headers = list(live.get("headers") or [])
        fmt_grid = list(live.get("formatted_grid") or [])
        reserved_rows = used_rows_by_sheet.setdefault(target_sheet, set())
        target_row_idx, err_msg = _scan_live_sheet_for_item(
            fmt_grid,
            headers,
            item,
            target_sheet,
            reserved_rows,
            allow_idempotent_existing=allow_idempotent_existing,
        )
        if err_msg == _IDEMPOTENT_SKIP_MARKER and target_row_idx is not None:
            reserved_rows.add(target_row_idx)
            if already_synced_out is not None:
                already_synced_out.append(
                    {
                        "sheet_name": target_sheet,
                        "excel_row": target_row_idx + 1,
                        "sample_code": str(item.get("sample_code") or "").strip().upper(),
                        "source_flag": str(item.get("source_flag") or "-").strip() or "-",
                        "species": str(item.get("species_cn") or item.get("species") or ""),
                        "position": str(item.get("position") or "").strip().upper(),
                    }
                )
            continue
        if err_msg or target_row_idx is None:
            if err_msg:
                errors.append(err_msg)
            continue

        reserved_rows.add(target_row_idx)
        row_values = build_standard_row_values(item, headers if headers else None)
        plan_by_sheet.setdefault(target_sheet, []).append((item, target_row_idx, row_values))

    return plan_by_sheet, errors


def _resolve_sheet_write_targets(
    sheets: List[Tuple[SheetMeta, TabularDataset]],
    items: List[Dict[str, Any]],
) -> Tuple[Dict[str, List[Tuple[Dict[str, Any], int, List[str]]]], List[str]]:
    """兼容静态工作簿数据集的行号规划辅助（保留供既有单测直接调用）。"""
    live_equiv: Dict[str, Dict[str, Any]] = {}
    for meta, ds in sheets:
        title = meta.title.strip()
        fmt_grid = [list(ds.headers)] + [list(r) for r in ds.rows] if ds.headers else []
        live_equiv[title] = {"headers": list(ds.headers), "formatted_grid": fmt_grid}
    raw_plan, errors = plan_live_sheet_write_targets(live_equiv, items)
    excel_plan: Dict[str, List[Tuple[Dict[str, Any], int, List[str]]]] = {}
    for sheet_name, entries in raw_plan.items():
        excel_plan[sheet_name] = [
            (item, row_idx + 1, row_vals) for item, row_idx, row_vals in entries
        ]
    return excel_plan, errors


def _build_template_sheet_headers(
    include_20th_col: bool = True,
    *,
    is_phage: bool = False,
) -> List[str]:
    if is_phage:
        return list(STANDARD_PHAGE_PRESERVATION_HEADERS)
    headers = list(STANDARD_PRESERVATION_HEADERS)
    if include_20th_col:
        headers.append(_OPTIONAL_20TH_HEADER)
    return headers


def _extract_conflict_codes_from_errors(plan_errors: List[str]) -> List[str]:
    conflicts: List[str] = []
    for err in plan_errors:
        m = re.search(r"已存在编号\s+([A-Z0-9_-]+)", err)
        if m:
            code = m.group(1).upper()
            if code not in conflicts:
                conflicts.append(code)
    return conflicts


def _resolve_update_column_indexes(
    headers: List[str],
    updates: Dict[str, str],
) -> Tuple[List[Tuple[int, str, str]], List[str]]:
    """把入参键映射为远端真实列下标与实际列名，禁止修改主键编号列。"""
    resolved: List[Tuple[int, str, str]] = []
    unknown: List[str] = []
    for raw_k, raw_v in updates.items():
        clean_k = str(raw_k or "").strip()
        if not clean_k or clean_k in {"编号", "菌株编号", "sample_code", "sampleCode"}:
            continue
        fallback_tuple = _UPDATE_FIELD_FALLBACK_CANDIDATES.get(clean_k)
        if fallback_tuple:
            candidates = (*fallback_tuple, clean_k)
        else:
            mapped_header = _UPDATE_FIELD_TO_HEADER.get(clean_k, clean_k)
            candidates = (mapped_header, clean_k)
        col_idx = _find_header_index(headers, candidates)
        if col_idx is None:
            unknown.append(clean_k)
            continue
        actual_header = str(headers[col_idx]).strip() or candidates[0]
        resolved.append((col_idx, actual_header, "" if raw_v is None else str(raw_v).strip()))
    return resolved, unknown


def _resolve_clear_target_sheet(
    item: Dict[str, Any],
    overrides: Optional[Dict[str, str]],
) -> str:
    """解析待清理行对应的目标远端工作表名，并应用沙盒覆写映射。"""
    explicit = str(item.get("sheet_name") or "").strip()
    if explicit:
        base_name = explicit
    else:
        genus = str(item.get("code_genus") or item.get("genus_code") or "").strip().upper()
        if not genus:
            sample_code = str(item.get("sample_code") or "").strip().upper()
            match = _GENUS_CODE_RE.match(sample_code[:4]) or (
                _GENUS_CODE_RE.match("ZJ") if sample_code.startswith("ZJ") else None
            )
            if match:
                genus = match.group(1)
        base_name = "杂菌" if genus == "ZJ" else genus
    if overrides and base_name in overrides:
        return overrides[base_name]
    return base_name


def _is_example_grid_row(raw_row: Sequence[Any], code_col: int) -> bool:
    """判断远端行是否为示例行（严禁清理）。"""
    if code_col < 0 or code_col >= len(raw_row):
        return False
    cell_text = str(raw_row[code_col]).strip()
    return cell_text.startswith("示例") or "示例:" in cell_text or "示例：" in cell_text


def _locate_row_index_for_clear(
    fmt_grid: List[List[Any]],
    code_col: int,
    clean_code: str,
    remote_row_index: Any,
) -> Optional[int]:
    """按主键重定位目标行 0-based 索引（仅操作 row_idx >= 2 且非示例行）。"""
    if len(fmt_grid) <= 2:
        return None
    if remote_row_index is not None and remote_row_index != "":
        try:
            parsed_row = int(remote_row_index)
        except (TypeError, ValueError):
            parsed_row = -1
        for cand_idx in (parsed_row - 1, parsed_row):
            if 2 <= cand_idx < len(fmt_grid):
                row = fmt_grid[cand_idx]
                if (
                    not _is_example_grid_row(row, code_col)
                    and code_col < len(row)
                    and str(row[code_col]).strip().upper() == clean_code
                ):
                    return cand_idx

    for r_idx in range(2, len(fmt_grid)):
        row = fmt_grid[r_idx]
        if _is_example_grid_row(row, code_col):
            continue
        if code_col < len(row) and str(row[code_col]).strip().upper() == clean_code:
            return r_idx
    return None


class _StageOccupancyConflictError(RuntimeError):
    """写前单点复核发现计划目标行已有数据占用，支持上层在未落盘前重扫纠偏。"""

    def __init__(self, message: str, *, sheet_name: str, row_idx: int) -> None:
        super().__init__(message)
        self.sheet_name = sheet_name
        self.row_idx = row_idx


class _PartialDispatchError(RuntimeError):
    """跨表批量写入在部分分表已提交后于后续分表失败时携带已提交、回滚结果与全量计划记录。"""

    def __init__(
        self,
        message: str,
        *,
        committed_rows: List[Dict[str, Any]],
        planned_rows: List[Dict[str, Any]],
        rolled_back_codes: Optional[List[str]] = None,
        rollback_failed_codes: Optional[List[str]] = None,
    ) -> None:
        super().__init__(message)
        self.committed_rows = committed_rows
        self.planned_rows = planned_rows
        self.rolled_back_codes = list(rolled_back_codes or [])
        self.rollback_failed_codes = list(rollback_failed_codes or [])


class TencentDocsBrowserWriter(RemoteSheetWriter):
    """基于持久化浏览器会话与 SpreadsheetApp.behaviorApi 的腾讯文档结构化安全直写器。"""

    def __init__(
        self,
        browser_connector: Optional[TencentDocsBrowserConnector] = None,
        *,
        allowed_sheet_names: Optional[Set[str]] = None,
        sheet_name_overrides: Optional[Dict[str, str]] = None,
        session_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.connector = browser_connector or TencentDocsBrowserConnector()
        self.allowed_sheet_names = set(allowed_sheet_names) if allowed_sheet_names is not None else None
        self.sheet_name_overrides = dict(sheet_name_overrides or {})
        self.session_factory = session_factory

    def _effective_allowed_sheets(self, scoped_sheets: Optional[Set[str]] = None) -> Optional[Set[str]]:
        if self.allowed_sheet_names is not None:
            return self.allowed_sheet_names
        if scoped_sheets:
            return set(scoped_sheets)
        return None

    def _open_session(self, config: Dict[str, Any], *, scoped_sheets: Optional[Set[str]] = None) -> Any:
        allowed = self._effective_allowed_sheets(scoped_sheets)
        if self.session_factory is not None:
            return self.session_factory(
                config,
                allowed_sheet_names=allowed,
                browser_connector=self.connector,
            )
        return TencentDocsSheetDBSession(
            config,
            allowed_sheet_names=allowed,
            browser_connector=self.connector,
            headless=True,
        )

    def _check_login_if_live(self, config: Dict[str, Any]) -> Optional[str]:
        if self.session_factory is not None:
            return None
        status = self.connector.get_login_status(config)
        if not status.get("logged_in"):
            return "尚未完成腾讯文档扫码登录或会话已失效，请重新扫码后再试。"
        return None

    def _invalidate_cache_quietly(self, config: Dict[str, Any]) -> None:
        invalidate = getattr(self.connector, "invalidate_cached_export", None)
        if callable(invalidate):
            try:
                invalidate(config)
            except Exception as exc:
                logger.debug("失效远端导出缓存失败（忽略）: %s", exc)

    def _match_written_row_against_rows(
        self,
        headers: List[str],
        rows: List[List[Any]],
        written_row: Dict[str, Any],
        target_sheet: str,
    ) -> Tuple[bool, Optional[str]]:
        code = str(written_row["sample_code"]).strip().upper()
        c_idx = _find_header_index(headers, ("编号", "菌株编号", "sample_code"))
        f_idx = _find_header_index(headers, ("标识", "flag"))
        s_idx = _find_header_index(headers, ("种名", "物种", "species"))
        p_idx = _find_header_index(headers, ("保存位置", "位置", "location"))
        matched_row = None
        if c_idx is not None:
            for row in rows:
                if c_idx < len(row) and str(row[c_idx]).strip().upper() == code:
                    matched_row = row
                    break
        if matched_row is None:
            return False, f"{code} 未在远端工作表「{target_sheet}」中找到"
        exp_pos = str(written_row["position"]).strip().upper()
        exp_species = str(written_row["species"]).strip()
        exp_flag = str(written_row["source_flag"]).strip()
        got_pos = str(matched_row[p_idx]).strip().upper() if p_idx is not None and p_idx < len(matched_row) else ""
        got_species = str(matched_row[s_idx]).strip() if s_idx is not None and s_idx < len(matched_row) else ""
        got_flag = str(matched_row[f_idx]).strip() if f_idx is not None and f_idx < len(matched_row) else ""
        if got_pos != exp_pos or (exp_species and got_species != exp_species) or (exp_flag and got_flag != exp_flag):
            return (
                False,
                f"{code} 字段核对不一致: pos={got_pos}/{exp_pos}, species={got_species}/{exp_species}, flag={got_flag}/{exp_flag}",
            )
        return True, None

    def _verify_exported_rows(
        self,
        post_sheets: List[Tuple[SheetMeta, TabularDataset]],
        written_rows: List[Dict[str, Any]],
    ) -> Tuple[List[str], List[str], List[str]]:
        sheet_map = {meta.title.strip(): ds for meta, ds in post_sheets}
        synced: List[str] = []
        failed: List[str] = []
        mismatches: List[str] = []

        for w in written_rows:
            code = str(w["sample_code"]).strip().upper()
            target_sheet = str(w["sheet_name"]).strip()
            ds = sheet_map.get(target_sheet)
            if ds is None:
                failed.append(code)
                mismatches.append(f"导出未找到工作表 {target_sheet}")
                continue
            ok_row, err_msg = self._match_written_row_against_rows(
                list(ds.headers), list(ds.rows), w, target_sheet
            )
            if ok_row:
                synced.append(code)
            else:
                failed.append(code)
                if err_msg:
                    mismatches.append(err_msg)

        return synced, failed, mismatches

    def _verify_live_written_rows(
        self,
        db: Any,
        written_rows: List[Dict[str, Any]],
    ) -> Tuple[List[str], List[str], List[str]]:
        """写后同会话实时回读核对，确认保存已落盘时免除二次冷启动全工作簿导出。"""
        by_sheet: Dict[str, Dict[str, Any]] = {}
        synced: List[str] = []
        failed: List[str] = []
        mismatches: List[str] = []
        for w in written_rows:
            code = str(w["sample_code"]).strip().upper()
            target_sheet = str(w["sheet_name"]).strip()
            if target_sheet not in by_sheet:
                by_sheet[target_sheet] = db.read_sheet_live(target_sheet)
            live = by_sheet[target_sheet]
            headers = list(live.get("headers") or [])
            fmt_grid = list(live.get("formatted_grid") or [])
            data_rows = fmt_grid[1:] if len(fmt_grid) > 1 else []
            ok_row, err_msg = self._match_written_row_against_rows(headers, data_rows, w, target_sheet)
            if ok_row:
                synced.append(code)
            else:
                failed.append(code)
                if err_msg:
                    mismatches.append(err_msg)
        return synced, failed, mismatches

    def _export_and_verify(
        self,
        config: Dict[str, Any],
        written_rows: List[Dict[str, Any]],
        format_warnings: List[str],
        *,
        idempotent_recovered: bool = False,
    ) -> RemoteWriteResult:
        attempted_codes = [w["sample_code"] for w in written_rows]
        try:
            post_sheets = self.connector._export_sheets_with_browser(config, force_refresh=True)
        except Exception as exc:
            return RemoteWriteResult(
                ok=False,
                verified=False,
                failed_codes=attempted_codes,
                message=f"已写入远端但跨会话导出回读校验失败: {exc}",
                details={
                    "error_code": "verify_failed",
                    "partial_synced": False,
                    "written_rows": written_rows,
                },
            )

        synced, failed, mismatches = self._verify_exported_rows(post_sheets, written_rows)
        ok = len(failed) == 0
        partial_synced = bool(synced and failed)
        if ok:
            suffix = "（经跨会话幂等复核确认已落盘）" if idempotent_recovered else ""
            msg = f"已写入并通过跨会话导出逐字段校验 {len(synced)} 条记录{suffix}。"
        elif partial_synced:
            msg = (
                f"部分分表/记录已写入成功 ({', '.join(synced)})，部分失败 ({', '.join(failed)}): "
                f"{'; '.join(mismatches[:2])}"
            )
        else:
            msg = f"部分记录跨会话校验失败 ({', '.join(failed)}): {'; '.join(mismatches[:2])}"
        error_code = None if ok else ("partial_verify_failed" if synced else "verify_failed")
        return RemoteWriteResult(
            ok=ok,
            verified=ok,
            synced_codes=synced,
            failed_codes=failed,
            message=msg,
            details={
                "error_code": error_code,
                "partial_synced": partial_synced,
                "idempotent_recovered": idempotent_recovered and ok,
                "written_rows": written_rows,
                "mismatches": mismatches,
                "format_warnings": format_warnings,
            },
        )

    def _read_stage_occupancy_map(
        self,
        db: Any,
        sheet_name: str,
        coords: List[Tuple[int, int]],
    ) -> Dict[Tuple[int, int], str]:
        if not coords:
            return {}
        if hasattr(db, "read_cells_batch_live"):
            batch_res = db.read_cells_batch_live(sheet_name, coords)
            return {k: str(v.get("display") or "").strip() for k, v in batch_res.items()}
        return {
            (r, c): str(db.read_cell_live(sheet_name, r, c).get("display") or "").strip()
            for r, c in coords
        }

    def _stage_plan_updates(
        self,
        db: Any,
        live_sheets: Dict[str, Dict[str, Any]],
        plan_by_sheet: Dict[str, List[Tuple[Dict[str, Any], int, List[str]]]],
    ) -> Tuple[List[Tuple[str, List[CellUpdate], List[Dict[str, Any]], List[CellUpdate]]], List[Dict[str, Any]]]:
        staged_batches: List[Tuple[str, List[CellUpdate], List[Dict[str, Any]], List[CellUpdate]]] = []
        planned_rows: List[Dict[str, Any]] = []
        for sheet_name, entries in plan_by_sheet.items():
            headers = list(live_sheets[sheet_name].get("headers") or [])
            fmt_grid = list(live_sheets[sheet_name].get("formatted_grid") or [])
            found_code_col = _find_header_index(headers, ("编号", "菌株编号", "sample_code"))
            found_name_col = _find_header_index(headers, ("种名", "物种", "species", "name"))
            date_col = _find_header_index(headers, ("入库时间", "日期", "collection_date", "storage_date"))
            code_col = found_code_col if found_code_col is not None else 0
            is_phage_headers = bool({"噬菌体原始编号", "毒株来源", "最适宿主菌编号"} & {str(h).strip() for h in headers})
            name_col = found_name_col if found_name_col is not None else (4 if is_phage_headers else 2)

            check_coords: List[Tuple[int, int]] = []
            for _item, row_idx, _row_values in entries:
                check_coords.append((row_idx, code_col))
                check_coords.append((row_idx, name_col))
                if date_col is not None:
                    check_coords.append((row_idx, date_col))
            live_map = self._read_stage_occupancy_map(db, sheet_name, check_coords)

            cell_updates: List[CellUpdate] = []
            rollback_updates: List[CellUpdate] = []
            sheet_written: List[Dict[str, Any]] = []
            for item, row_idx, row_values in entries:
                expected_code = str(item.get("sample_code") or "").strip().upper()
                c_txt = live_map.get((row_idx, code_col), "").upper()
                n_txt = live_map.get((row_idx, name_col), "")
                d_txt = live_map.get((row_idx, date_col), "") if date_col is not None else ""
                if n_txt or d_txt or (c_txt and c_txt != expected_code):
                    logger.warning(
                        "分表「%s」第 %d 行写入前预检发现单元格已被占用 "
                        "(expected=%s, live_code=%s, live_name=%s, live_date=%s)",
                        sheet_name,
                        row_idx + 1,
                        expected_code,
                        c_txt,
                        n_txt,
                        d_txt,
                    )
                    raise _StageOccupancyConflictError(
                        f"分表「{sheet_name}」第 {row_idx + 1} 行在写入前已被并发占用，已安全中止防覆写。",
                        sheet_name=sheet_name,
                        row_idx=row_idx,
                    )
                prev_row = fmt_grid[row_idx] if row_idx < len(fmt_grid) else []
                for col_idx, val in enumerate(row_values):
                    if val != "":
                        cell_updates.append(CellUpdate(row=row_idx, col=col_idx, value=val))
                        prev_val = prev_row[col_idx] if col_idx < len(prev_row) else ""
                        rollback_updates.append(
                            CellUpdate(row=row_idx, col=col_idx, value=prev_val if prev_val != "" else None)
                        )
                sheet_written.append(
                    {
                        "sheet_name": sheet_name,
                        "excel_row": row_idx + 1,
                        "sample_code": expected_code,
                        "source_flag": str(item.get("source_flag") or "-").strip() or "-",
                        "species": str(row_values[name_col] if name_col < len(row_values) else ""),
                        "position": str(item.get("position") or "").strip().upper(),
                    }
                )
            staged_batches.append((sheet_name, cell_updates, sheet_written, rollback_updates))
            planned_rows.extend(sheet_written)
        return staged_batches, planned_rows

    def _rollback_dispatched_sheets(
        self,
        db: Any,
        committed_batches: List[Tuple[str, List[Dict[str, Any]], List[CellUpdate]]],
    ) -> Tuple[List[str], List[str]]:
        """跨表写入中断后逆序回滚已提交分表的单元格变更，降低远端半写入残留风险。"""
        rolled_back_codes: List[str] = []
        rollback_failed_codes: List[str] = []
        for s_name, s_rows, rb_updates in reversed(committed_batches):
            codes = [str(r.get("sample_code") or "").upper() for r in s_rows]
            if not rb_updates:
                rolled_back_codes.extend(codes)
                continue
            try:
                rb_res = db.batch_set_cells(s_name, rb_updates)
                if rb_res.ok:
                    rolled_back_codes.extend(codes)
                else:
                    rollback_failed_codes.extend(codes)
            except Exception as rb_exc:
                logger.warning("跨表写入失败后回滚分表「%s」异常: %s", s_name, rb_exc)
                rollback_failed_codes.extend(codes)
        if rolled_back_codes:
            try:
                db.wait_until_saved(timeout_sec=6.0)
            except Exception as wait_exc:
                logger.debug("回滚后等待保存异常（忽略）: %s", wait_exc)
        return rolled_back_codes, rollback_failed_codes

    def _dispatch_plan_updates(
        self,
        db: Any,
        live_sheets: Dict[str, Dict[str, Any]],
        plan_by_sheet: Dict[str, List[Tuple[Dict[str, Any], int, List[str]]]],
    ) -> Tuple[List[Dict[str, Any]], bool]:
        staged_batches, planned_rows = self._stage_plan_updates(db, live_sheets, plan_by_sheet)
        written_rows: List[Dict[str, Any]] = []
        committed_batches: List[Tuple[str, List[Dict[str, Any]], List[CellUpdate]]] = []
        dispatched = False
        if hasattr(db, "mark_pre_mutation_state"):
            db.mark_pre_mutation_state()
        for sheet_name, cell_updates, sheet_written, rollback_updates in staged_batches:
            try:
                res = db.batch_set_cells(sheet_name, cell_updates)
                if not res.ok:
                    raise RuntimeError(res.error or f"工作表「{sheet_name}」结构化写回失败")
            except Exception as exc:
                if committed_batches:
                    rb_codes, rb_failed = self._rollback_dispatched_sheets(db, committed_batches)
                    raise _PartialDispatchError(
                        str(exc),
                        committed_rows=list(written_rows),
                        planned_rows=planned_rows,
                        rolled_back_codes=rb_codes,
                        rollback_failed_codes=rb_failed,
                    ) from exc
                raise
            dispatched = True
            written_rows.extend(sheet_written)
            committed_batches.append((sheet_name, sheet_written, rollback_updates))
        return written_rows, dispatched

    def _handle_write_exception(
        self,
        config: Dict[str, Any],
        items: List[Dict[str, Any]],
        exc: Exception,
        *,
        written_rows: List[Dict[str, Any]],
        dispatched: bool,
        verify_after_write: bool,
        format_warnings: List[str],
    ) -> RemoteWriteResult:
        partial_committed = getattr(exc, "committed_rows", None)
        partial_planned = getattr(exc, "planned_rows", None)
        rolled_back_codes = list(getattr(exc, "rolled_back_codes", None) or [])
        rollback_failed_codes = list(getattr(exc, "rollback_failed_codes", None) or [])
        all_codes = [str(it.get("sample_code") or "").upper() for it in items]

        if rolled_back_codes and not rollback_failed_codes:
            self._invalidate_cache_quietly(config)
            return RemoteWriteResult(
                ok=False,
                verified=False,
                synced_codes=[],
                failed_codes=all_codes,
                message=f"多表写入在后续分表中断，已自动回滚前序写入 ({', '.join(rolled_back_codes)}): {exc}",
                details={
                    "error_code": "write_rolled_back",
                    "rolled_back": True,
                    "rolled_back_codes": rolled_back_codes,
                    "partial_synced": False,
                    "format_warnings": format_warnings,
                },
            )

        rows_to_verify = list(partial_planned or partial_committed or written_rows)
        has_dispatched = dispatched or bool(partial_committed)
        if has_dispatched and rows_to_verify and verify_after_write:
            recovered = self._export_and_verify(
                config,
                rows_to_verify,
                format_warnings,
                idempotent_recovered=True,
            )
            if recovered.ok or recovered.details.get("partial_synced"):
                return recovered
        if partial_committed:
            rb_set = set(rolled_back_codes)
            synced_codes = [
                str(r.get("sample_code") or "").upper()
                for r in partial_committed
                if str(r.get("sample_code") or "").upper() not in rb_set
            ]
            synced_set = set(synced_codes)
            failed_codes = [c for c in all_codes if c not in synced_set]
            return RemoteWriteResult(
                ok=False,
                verified=False,
                synced_codes=synced_codes,
                failed_codes=failed_codes,
                message=f"部分分表写入后远端结构化写入中断: {exc}",
                details={
                    "error_code": "partial_verify_failed" if verify_after_write else "write_failed",
                    "partial_synced": bool(synced_codes),
                    "rolled_back_codes": rolled_back_codes,
                    "rollback_failed_codes": rollback_failed_codes,
                    "written_rows": partial_committed,
                },
            )
        return RemoteWriteResult(
            ok=False,
            failed_codes=[str(it.get("sample_code") or "") for it in items],
            message=f"远端结构化写入未完成: {exc}",
            details={"error_code": "write_failed"},
        )

    def _read_live_sheet_safe(
        self,
        db: Any,
        sheet_name: str,
        *,
        wait_stable: bool = False,
    ) -> Dict[str, Any]:
        """兼容支持与不支持 `wait_stable` 关键字参数的远端读表桩。"""
        if not wait_stable:
            return db.read_sheet_live(sheet_name)
        read_fn = db.read_sheet_live
        try:
            params = inspect.signature(read_fn).parameters
            supports_wait = "wait_stable" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            supports_wait = False
        if supports_wait:
            return read_fn(sheet_name, wait_stable=True)
        return read_fn(sheet_name)

    def _plan_and_dispatch_in_session(
        self,
        db: Any,
        items: List[Dict[str, Any]],
        target_sheets: List[str],
        format_warnings: List[str],
        *,
        allow_idempotent_existing: bool,
    ) -> Tuple[Optional[RemoteWriteResult], List[Dict[str, Any]], List[Dict[str, Any]], bool]:
        """读取实时工作表、规划写入位置并下发；若尚未写入时遇懒加载滞后占用则自动重扫纠偏。"""
        live_sheets = {tname: self._read_live_sheet_safe(db, tname, wait_stable=False) for tname in target_sheets}
        max_stage_retries = 2

        for attempt in range(max_stage_retries + 1):
            truncated_sheets = [tname for tname, live in live_sheets.items() if live.get("truncated")]
            if truncated_sheets:
                return (
                    RemoteWriteResult(
                        ok=False,
                        failed_codes=[str(it.get("sample_code") or "") for it in items],
                        message=(
                            f"工作表「{', '.join(truncated_sheets)}」行数超过单次扫描上限，"
                            "已安全中止写入以防遗漏重复编号或占位行。"
                        ),
                        details={
                            "error_code": "write_failed",
                            "truncated_sheets": truncated_sheets,
                            "format_warnings": format_warnings,
                        },
                    ),
                    [],
                    [],
                    False,
                )

            already_synced_rows: List[Dict[str, Any]] = []
            plan_by_sheet, plan_errors = plan_live_sheet_write_targets(
                live_sheets,
                items,
                sheet_name_overrides=self.sheet_name_overrides,
                allow_idempotent_existing=allow_idempotent_existing,
                already_synced_out=already_synced_rows,
            )
            if plan_errors:
                conflicts = _extract_conflict_codes_from_errors(plan_errors)
                return (
                    RemoteWriteResult(
                        ok=False,
                        failed_codes=[str(it.get("sample_code") or "") for it in items],
                        message="; ".join(plan_errors[:3]),
                        details={
                            "error_code": "code_conflict" if conflicts else "write_failed",
                            "conflict_codes": conflicts,
                            "errors": plan_errors,
                            "format_warnings": format_warnings,
                        },
                    ),
                    [],
                    [],
                    False,
                )

            if not plan_by_sheet and already_synced_rows:
                synced_codes = [w["sample_code"] for w in already_synced_rows]
                return (
                    RemoteWriteResult(
                        ok=True,
                        verified=True,
                        synced_codes=synced_codes,
                        message=f"经远端实时比对，{len(synced_codes)} 条记录已幂等落盘，无需重复写入。",
                        details={
                            "written_rows": already_synced_rows,
                            "idempotent_skipped_codes": synced_codes,
                            "verify_channel": "live_idempotent_skip",
                            "format_warnings": format_warnings,
                        },
                    ),
                    [],
                    [],
                    False,
                )

            try:
                written_rows, dispatched = self._dispatch_plan_updates(db, live_sheets, plan_by_sheet)
                return None, already_synced_rows, written_rows, dispatched
            except _StageOccupancyConflictError as exc:
                if attempt >= max_stage_retries:
                    raise
                logger.warning(
                    "分表「%s」第 %d 行疑因懒加载未水合导致预检占用，等待水合稳定后重扫重规划 (%d/%d): %s",
                    exc.sheet_name,
                    exc.row_idx + 1,
                    attempt + 1,
                    max_stage_retries,
                    exc,
                )
                time.sleep(0.4)
                live_sheets[exc.sheet_name] = self._read_live_sheet_safe(
                    db, exc.sheet_name, wait_stable=True
                )

        raise RuntimeError("远端结构化写入规划重试超限。")

    def write_strain_items(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        items: List[Dict[str, Any]],
        *,
        verify_after_write: bool = True,
        allow_idempotent_existing: bool = False,
    ) -> RemoteWriteResult:
        del secrets
        if not items:
            return RemoteWriteResult(ok=True, verified=True, message="没有需要写回远端的记录。")

        fmt_check = validate_preservation_items_format(items)
        if not fmt_check["ok"]:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message="; ".join(fmt_check["errors"][:3]),
                details={
                    "error_code": "format_invalid",
                    "format_errors": fmt_check["errors"],
                    "format_warnings": fmt_check["warnings"],
                },
            )

        login_err = self._check_login_if_live(config)
        if login_err:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message=login_err,
                details={"error_code": "login_required"},
            )

        target_sheets = sorted({_resolve_target_sheet_name(it, self.sheet_name_overrides) for it in items})
        written_rows: List[Dict[str, Any]] = []
        already_synced_rows: List[Dict[str, Any]] = []
        dispatched = False
        save_uncertain = False
        live_verified_ok = False

        try:
            with self._open_session(config, scoped_sheets=set(target_sheets)) as db:
                available_titles = {s["title"] for s in db.list_sheets_live()}
                missing_sheets = [t for t in target_sheets if t not in available_titles]
                if missing_sheets:
                    return RemoteWriteResult(
                        ok=False,
                        failed_codes=[str(it.get("sample_code") or "") for it in items],
                        message=f"远端文档缺少属分表: {', '.join(missing_sheets)}，请先新建对应属表并同步到远程。",
                        details={
                            "error_code": "missing_sheets",
                            "missing_sheets": missing_sheets,
                            "format_warnings": fmt_check["warnings"],
                        },
                    )

                early_res, already_synced_rows, written_rows, dispatched = self._plan_and_dispatch_in_session(
                    db,
                    items,
                    target_sheets,
                    fmt_check["warnings"],
                    allow_idempotent_existing=allow_idempotent_existing,
                )
                if early_res is not None:
                    return early_res

                save_state = db.wait_until_saved(timeout_sec=12.0)
                if not save_state.get("saved"):
                    save_uncertain = True
                    logger.warning("远端保存提示等待超时，将通过跨会话导出执行幂等复核: %s", save_state)
                elif verify_after_write and written_rows:
                    lv_synced, lv_failed, _lv_mm = self._verify_live_written_rows(db, written_rows)
                    if not lv_failed and len(lv_synced) == len(written_rows):
                        live_verified_ok = True
        except Exception as exc:
            logger.error("腾讯文档结构化写回中断: %s", exc)
            return self._handle_write_exception(
                config,
                items,
                exc,
                written_rows=written_rows,
                dispatched=dispatched,
                verify_after_write=verify_after_write,
                format_warnings=fmt_check["warnings"],
            )

        all_written_rows = already_synced_rows + written_rows
        attempted_codes = [w["sample_code"] for w in all_written_rows]
        if not verify_after_write:
            self._invalidate_cache_quietly(config)
            return RemoteWriteResult(
                ok=True,
                verified=False,
                synced_codes=attempted_codes,
                message=f"已通过结构化通道写入 {len(attempted_codes)} 条菌株记录。",
                details={"written_rows": all_written_rows, "format_warnings": fmt_check["warnings"]},
            )

        if live_verified_ok:
            self._invalidate_cache_quietly(config)
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=attempted_codes,
                message=f"已写入并通过同会话实时回读校验 {len(attempted_codes)} 条记录。",
                details={
                    "written_rows": all_written_rows,
                    "idempotent_skipped_codes": [w["sample_code"] for w in already_synced_rows],
                    "verify_channel": "live_session",
                    "format_warnings": fmt_check["warnings"],
                },
            )

        export_res = self._export_and_verify(
            config, all_written_rows, fmt_check["warnings"], idempotent_recovered=save_uncertain
        )
        if already_synced_rows:
            export_res.details["idempotent_skipped_codes"] = [w["sample_code"] for w in already_synced_rows]
        return export_res

    def _register_genus_in_summary(
        self,
        db: Any,
        *,
        code: str,
        genus_cn: str,
        existing_titles: Set[str],
    ) -> str:
        """在远端 `编码汇总` 工作表前两列查重并安全追加属名与属码，绝不触碰第 2 列及以后。"""
        if "编码汇总" not in existing_titles:
            return "summary_missing"
        sum_live = db.read_sheet_live("编码汇总", max_cols=3)
        if sum_live.get("truncated"):
            logger.warning("远端「编码汇总」行数超过单次扫描上限，跳过自动登记属码 %s。", code)
            return "summary_truncated"
        fmt_grid = list(sum_live.get("formatted_grid") or [])
        last_non_empty_row = -1
        target_col = 1
        if fmt_grid:
            r0 = fmt_grid[0]
            r0_c0 = str(r0[0]).strip() if len(r0) > 0 else ""
            r0_c1 = str(r0[1]).strip() if len(r0) > 1 else ""
            r0_c2 = str(r0[2]).strip() if len(r0) > 2 else ""
            if r0_c0 or r0_c1 or r0_c2:
                last_non_empty_row = 0
            if is_phage_genus_code(code) and ("噬菌体" in r0_c2 or "phage" in r0_c2.lower()):
                target_col = 2

        for row_idx in range(1, len(fmt_grid)):
            row = fmt_grid[row_idx]
            c0 = str(row[0]).strip() if len(row) > 0 else ""
            c1 = str(row[1]).strip() if len(row) > 1 else ""
            c2 = str(row[2]).strip() if len(row) > 2 else ""
            if c1.upper() == code or c2.upper() == code:
                return "already_exists"
            if c0 or c1 or c2:
                last_non_empty_row = row_idx

        target_r = last_non_empty_row + 1
        c0_live = db.read_cell_live("编码汇总", target_r, 0)
        ct_live = db.read_cell_live("编码汇总", target_r, target_col)
        if str(c0_live.get("display") or "").strip() or str(ct_live.get("display") or "").strip():
            logger.warning("编码汇总第 %d 行目标列已被占用，跳过写入防覆写。", target_r + 1)
            return "conflict_aborted"

        sum_res = db.batch_set_cells(
            "编码汇总",
            [
                CellUpdate(row=target_r, col=0, value=str(genus_cn or "").strip()),
                CellUpdate(row=target_r, col=target_col, value=code),
            ],
        )
        if not sum_res.ok:
            logger.warning("写入编码汇总第 %d 行失败: %s", target_r + 1, sum_res.error)
            return "write_failed"
        db.wait_until_saved(timeout_sec=12.0)
        return "inserted"

    def ensure_genus_sheet(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        *,
        genus_code: str,
        genus_cn: str,
        genus_latin: str = "",
        sheet_name: Optional[str] = None,
        include_20th_col: bool = True,
        register_in_summary: bool = True,
    ) -> Dict[str, Any]:
        del secrets
        code = str(genus_code or "").strip().upper()
        if not _GENUS_CODE_RE.match(code):
            return {"ok": False, "error_code": "format_invalid", "message": "属码必须为 4 位大写字母或 ZJ。"}
        default_title = "杂菌" if code == "ZJ" else code
        target_sheet = self.sheet_name_overrides.get(default_title) or (
            str(sheet_name or default_title).strip() or default_title
        )
        if target_sheet == "编码汇总":
            return {"ok": False, "error_code": "forbidden_sheet", "message": "禁止覆盖或创建汇总表。"}

        login_err = self._check_login_if_live(config)
        if login_err:
            return {"ok": False, "error_code": "login_required", "message": login_err}

        allow_summary_write = (
            self.allowed_sheet_names is None or "编码汇总" in self.allowed_sheet_names
        )
        use_summary_scope = register_in_summary and allow_summary_write
        scoped_sheets = {target_sheet, "编码汇总"} if use_summary_scope else {target_sheet}

        is_phage_sheet = is_phage_genus_code(code)
        headers = _build_template_sheet_headers(
            include_20th_col=include_20th_col,
            is_phage=is_phage_sheet,
        )
        example_species = f"{(genus_latin or genus_cn).strip() or code} example"
        if is_phage_sheet:
            example_row = [f"示例：{code}0000", "-", f"{code}-AA-00~00", "2026-01-01", example_species]
        else:
            example_row = [f"示例：{code}0000", "-", example_species, f"{code}-AA-00~00", "2026-01-01"]
        summary_registered = "skipped"

        try:
            with self._open_session(config, scoped_sheets=scoped_sheets) as db:
                existing_titles = {s["title"] for s in db.list_sheets_live()}
                repaired = False
                if target_sheet in existing_titles:
                    head_live = db.read_sheet_live(target_sheet, max_rows=3)
                    head_grid = list(head_live.get("formatted_grid") or [])
                    first_row = [str(c).strip() for c in (head_grid[0] if head_grid else [])]
                    has_code_header = any(c in {"编号", "菌株编号", "sample_code"} for c in first_row)
                    if not has_code_header:
                        repaired = True
                    else:
                        return {
                            "ok": True,
                            "already_exists": True,
                            "created": False,
                            "sheet_name": target_sheet,
                            "genus_code": code,
                            "summary_registered": (
                                "skipped_by_whitelist"
                                if (register_in_summary and not allow_summary_write)
                                else "skipped"
                            ),
                            "message": f"远端分表「{target_sheet}」已存在。",
                        }

                created_here = False
                if not repaired:
                    create_res = db.create_sheet(
                        target_sheet, row_count=200, col_count=max(24, len(headers))
                    )
                    if not create_res.ok:
                        return {
                            "ok": False,
                            "error_code": "write_failed",
                            "message": create_res.error or f"创建远端分表「{target_sheet}」失败。",
                        }
                    created_here = True

                if hasattr(db, "mark_pre_mutation_state"):
                    db.mark_pre_mutation_state()
                updates = [CellUpdate(row=0, col=c_idx, value=val) for c_idx, val in enumerate(headers)]
                updates.extend(CellUpdate(row=1, col=c_idx, value=val) for c_idx, val in enumerate(example_row))
                fill_res = db.batch_set_cells(target_sheet, updates)
                if not fill_res.ok:
                    if created_here:
                        try:
                            db.delete_sheet(target_sheet)
                        except Exception as rb_exc:
                            logger.warning("新建分表写表头失败后回滚删除「%s」失败: %s", target_sheet, rb_exc)
                    return {
                        "ok": False,
                        "error_code": "write_failed",
                        "rolled_back": created_here,
                        "message": fill_res.error or f"写入分表「{target_sheet}」标准表头失败。",
                    }
                db.set_freeze(target_sheet, row_count=1)
                db.wait_until_saved(timeout_sec=12.0)

                if not register_in_summary:
                    summary_registered = "skipped"
                elif not allow_summary_write:
                    summary_registered = "skipped_by_whitelist"
                else:
                    summary_registered = self._register_genus_in_summary(
                        db,
                        code=code,
                        genus_cn=genus_cn,
                        existing_titles=existing_titles,
                    )
        except Exception as exc:
            logger.error("新建远端属分表失败 (%s): %s", target_sheet, exc)
            return {"ok": False, "error_code": "write_failed", "message": f"新建远端属分表失败: {exc}"}

        self._invalidate_cache_quietly(config)
        action_verb = "补全修复" if repaired else "创建"
        return {
            "ok": True,
            "already_exists": bool(repaired),
            "created": not repaired,
            "repaired": bool(repaired),
            "sheet_name": target_sheet,
            "genus_code": code,
            "header_count": len(headers),
            "summary_registered": summary_registered,
            "message": f"已在远端{action_verb}标准 {len(headers)} 列属分表「{target_sheet}」。",
        }

    @staticmethod
    def _locate_row_and_build_deltas(
        fmt_grid: List[List[Any]],
        code_col: int,
        clean_code: str,
        col_specs: List[Tuple[int, str, str]],
        expected_excel_row: Optional[int],
    ) -> Tuple[Optional[int], List[CellUpdate], Dict[str, str]]:
        row_idx: Optional[int] = None
        if expected_excel_row is not None and expected_excel_row >= 2:
            cand_idx = expected_excel_row - 1
            if cand_idx < len(fmt_grid) and code_col < len(fmt_grid[cand_idx]):
                if str(fmt_grid[cand_idx][code_col]).strip().upper() == clean_code:
                    row_idx = cand_idx
        if row_idx is None:
            for idx in range(1, len(fmt_grid)):
                row = fmt_grid[idx]
                if code_col < len(row) and str(row[code_col]).strip().upper() == clean_code:
                    row_idx = idx
                    break
        if row_idx is None:
            return None, [], {}

        delta_updates: List[CellUpdate] = []
        updated_headers: Dict[str, str] = {}
        cur_row = fmt_grid[row_idx]
        for col_idx, hdr_name, new_val in col_specs:
            cur_val = str(cur_row[col_idx]).strip() if col_idx < len(cur_row) else ""
            if cur_val != new_val:
                delta_updates.append(CellUpdate(row=row_idx, col=col_idx, value=new_val))
                updated_headers[hdr_name] = new_val
        return row_idx, delta_updates, updated_headers

    def update_strain_fields_remote(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        *,
        sheet_name: str,
        sample_code: str,
        updates: Dict[str, str],
        expected_excel_row: Optional[int] = None,
    ) -> RemoteWriteResult:
        del secrets
        clean_code = str(sample_code or "").strip().upper()
        base_sheet = str(sheet_name or "").strip()
        target_sheet = self.sheet_name_overrides.get(base_sheet, base_sheet)
        if not clean_code or not target_sheet:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[clean_code],
                message="目标分表与菌株编号不能为空。",
                details={"error_code": "format_invalid"},
            )

        updates = _normalize_update_values(
            {str(k).strip(): ("" if v is None else str(v).strip()) for k, v in updates.items() if str(k).strip()}
        )
        code_prefix_match = re.match(r"^([A-Z]{4}|ZJ)", clean_code)
        derived_genus = code_prefix_match.group(1) if code_prefix_match else ""
        fmt_res = validate_preservation_field_updates(updates, genus_code=derived_genus)
        if not fmt_res["ok"]:
            errors = list(fmt_res["errors"])
            return RemoteWriteResult(
                ok=False,
                failed_codes=[clean_code],
                message="; ".join(errors[:3]),
                details={"error_code": "format_invalid", "format_errors": errors},
            )

        login_err = self._check_login_if_live(config)
        if login_err:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[clean_code],
                message=login_err,
                details={"error_code": "login_required"},
            )

        updated_headers: Dict[str, str] = {}
        resolved_excel_row = 0
        live_verified_ok = False
        try:
            with self._open_session(config, scoped_sheets={target_sheet}) as db:
                available = {s["title"] for s in db.list_sheets_live()}
                if target_sheet not in available:
                    return RemoteWriteResult(
                        ok=False,
                        failed_codes=[clean_code],
                        message=f"远端未找到工作表「{target_sheet}」。",
                        details={"error_code": "missing_sheets", "missing_sheets": [target_sheet]},
                    )
                live = db.read_sheet_live(target_sheet)
                if live.get("truncated"):
                    return RemoteWriteResult(
                        ok=False,
                        failed_codes=[clean_code],
                        message=(
                            f"工作表「{target_sheet}」行数超过单次扫描上限，"
                            "已安全中止定位与写入以防遗漏。"
                        ),
                        details={"error_code": "write_failed", "truncated_sheets": [target_sheet]},
                    )
                headers = list(live.get("headers") or [])
                fmt_grid = list(live.get("formatted_grid") or [])
                code_col = _find_header_index(headers, ("编号", "菌株编号", "sample_code"))
                if code_col is None:
                    raise RuntimeError(f"工作表「{target_sheet}」缺少编号列。")

                col_specs, unknown_cols = _resolve_update_column_indexes(headers, updates)
                if unknown_cols:
                    return RemoteWriteResult(
                        ok=False,
                        failed_codes=[clean_code],
                        message=f"远端工作表未包含目标列: {', '.join(unknown_cols)}",
                        details={"error_code": "format_invalid", "unknown_columns": unknown_cols},
                    )
                if not col_specs:
                    return RemoteWriteResult(
                        ok=True,
                        verified=True,
                        synced_codes=[clean_code],
                        message="没有需要变更的非主键字段。",
                    )

                row_idx, delta_updates, updated_headers = self._locate_row_and_build_deltas(
                    fmt_grid, code_col, clean_code, col_specs, expected_excel_row
                )
                if row_idx is None:
                    return RemoteWriteResult(
                        ok=False,
                        failed_codes=[clean_code],
                        message=f"远端工作表「{target_sheet}」未找到编号 {clean_code}。",
                        details={"error_code": "row_not_found"},
                    )

                resolved_excel_row = row_idx + 1
                if not delta_updates:
                    return RemoteWriteResult(
                        ok=True,
                        verified=True,
                        synced_codes=[clean_code],
                        message="远端数值与修改内容已一致，无需重复写入。",
                        details={"excel_row": resolved_excel_row, "updated_fields": {}},
                    )
                if hasattr(db, "mark_pre_mutation_state"):
                    db.mark_pre_mutation_state()
                write_res = db.batch_set_cells(target_sheet, delta_updates)
                if not write_res.ok:
                    raise RuntimeError(write_res.error or "更新远端单元格失败")
                save_state = db.wait_until_saved(timeout_sec=12.0)
                if save_state.get("saved") and not save_state.get("network_error"):
                    verify_live = db.read_sheet_live(target_sheet)
                    verify_headers = list(verify_live.get("headers") or [])
                    verify_grid = list(verify_live.get("formatted_grid") or [])
                    v_c_idx = _find_header_index(verify_headers, ("编号", "菌株编号", "sample_code"))
                    matched_live = next(
                        (
                            r for r in verify_grid[1:]
                            if v_c_idx is not None and v_c_idx < len(r) and str(r[v_c_idx]).strip().upper() == clean_code
                        ),
                        None,
                    )
                    if matched_live is not None:
                        live_verified_ok = True
                        for hdr_name, exp_val in updated_headers.items():
                            h_idx = _find_header_index(verify_headers, (hdr_name,))
                            got_val = (
                                str(matched_live[h_idx]).strip()
                                if h_idx is not None and h_idx < len(matched_live)
                                else ""
                            )
                            if not _values_match_after_roundtrip(hdr_name, exp_val, got_val):
                                live_verified_ok = False
                                break
        except Exception as exc:
            logger.error("远端单字段更新失败 (%s/%s): %s", target_sheet, clean_code, exc)
            return RemoteWriteResult(
                ok=False,
                failed_codes=[clean_code],
                message=f"远端字段更新失败: {exc}",
                details={"error_code": "write_failed"},
            )

        if live_verified_ok:
            self._invalidate_cache_quietly(config)
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=[clean_code],
                message=f"已更新远端 {clean_code} 的 {len(updated_headers)} 项字段并通过同会话实时校验。",
                details={
                    "excel_row": resolved_excel_row,
                    "updated_fields": updated_headers,
                    "sheet_name": target_sheet,
                    "verify_channel": "live_session",
                },
            )

        try:
            post_sheets = self.connector._export_sheets_with_browser(config, force_refresh=True)
            ds = next((d for m, d in post_sheets if m.title.strip() == target_sheet), None)
            if ds is None:
                raise RuntimeError(f"跨会话导出未找到工作表「{target_sheet}」")
            c_idx = _find_header_index(ds.headers, ("编号", "菌株编号", "sample_code"))
            matched = next(
                (r for r in ds.rows if c_idx is not None and c_idx < len(r) and str(r[c_idx]).strip().upper() == clean_code),
                None,
            )
            if matched is None:
                raise RuntimeError(f"跨会话导出未找到 {clean_code}")
            for hdr_name, exp_val in updated_headers.items():
                h_idx = _find_header_index(ds.headers, (hdr_name,))
                got_val = str(matched[h_idx]).strip() if h_idx is not None and h_idx < len(matched) else ""
                if not _values_match_after_roundtrip(hdr_name, exp_val, got_val):
                    raise RuntimeError(f"列「{hdr_name}」回读值 {got_val!r} 与预期 {exp_val!r} 不一致")
        except Exception as exc:
            return RemoteWriteResult(
                ok=False,
                verified=False,
                failed_codes=[clean_code],
                message=f"远端已写入但回读核对未通过: {exc}",
                details={"error_code": "verify_failed", "excel_row": resolved_excel_row},
            )

        return RemoteWriteResult(
            ok=True,
            verified=True,
            synced_codes=[clean_code],
            message=f"已更新远端 {clean_code} 的 {len(updated_headers)} 项字段并通过跨会话校验。",
            details={
                "excel_row": resolved_excel_row,
                "updated_fields": updated_headers,
                "sheet_name": target_sheet,
                "verify_channel": "export_verify",
            },
        )

    def _plan_batch_field_updates(
        self,
        db: Any,
        records_by_sheet: Dict[str, List[Dict[str, Any]]],
        failed_codes: List[str],
        failure_messages: List[str],
        *,
        force_overwrite: bool = False,
        skip_conflicts: bool = False,
    ) -> Tuple[
        Dict[str, List[CellUpdate]],
        Dict[str, Dict[str, Any]],
        Dict[str, Dict[str, Any]],
        List[Dict[str, Any]],
        List[Dict[str, Any]],
        int,
    ]:
        available = {s["title"] for s in db.list_sheets_live()}
        planned_cells: Dict[str, List[CellUpdate]] = {}
        details_by_code: Dict[str, Dict[str, Any]] = {}
        verification_plan: Dict[str, Dict[str, Any]] = {}
        all_conflicts: List[Dict[str, Any]] = []
        all_remote_newer: List[Dict[str, Any]] = []
        safe_push_count = 0

        for sheet_name, sheet_records in records_by_sheet.items():
            if sheet_name not in available:
                for item in sheet_records:
                    failed_codes.append(item["sample_code"])
                    failure_messages.append(f"远端缺少工作表「{sheet_name}」")
                continue
            live = db.read_sheet_live(sheet_name)
            if live.get("truncated"):
                for item in sheet_records:
                    failed_codes.append(item["sample_code"])
                    failure_messages.append(f"工作表「{sheet_name}」超过扫描上限")
                continue
            headers = list(live.get("headers") or [])
            fmt_grid = list(live.get("formatted_grid") or [])
            code_col = _find_header_index(headers, ("编号", "菌株编号", "sample_code"))
            if code_col is None:
                for item in sheet_records:
                    failed_codes.append(item["sample_code"])
                    failure_messages.append(f"工作表「{sheet_name}」缺少编号列")
                continue
            sheet_cells: List[CellUpdate] = []
            for item in sheet_records:
                clean_code = item["sample_code"]
                col_specs, unknown_cols = _resolve_update_column_indexes(headers, item["updates"])
                if unknown_cols:
                    failed_codes.append(clean_code)
                    failure_messages.append(
                        f"{clean_code}: 远端未包含列 {', '.join(unknown_cols[:3])}"
                    )
                    continue
                row_idx, _raw_deltas, _raw_headers = self._locate_row_and_build_deltas(
                    fmt_grid,
                    code_col,
                    clean_code,
                    col_specs,
                    item["expected_excel_row"],
                )
                if row_idx is None:
                    failed_codes.append(clean_code)
                    failure_messages.append(f"{clean_code}: 未找到远端行")
                    continue

                eval_res = evaluate_three_way_strain_push(
                    sample_code=clean_code,
                    sheet_name=sheet_name,
                    excel_row=row_idx + 1,
                    col_specs=col_specs,
                    remote_row=fmt_grid[row_idx],
                    baseline_fields=item.get("baseline_fields"),
                )
                safe_tuples = eval_res["safe_updates"]
                conflict_tuples = eval_res["conflict_updates"]
                safe_push_count += len(safe_tuples)
                all_conflicts.extend(eval_res["conflicts"])
                all_remote_newer.extend(eval_res["remote_newer_skipped"])

                chosen = list(safe_tuples)
                if force_overwrite:
                    chosen.extend(conflict_tuples)
                elif not skip_conflicts and conflict_tuples:
                    chosen = []

                delta_updates = [
                    CellUpdate(row=row_idx, col=c_idx, value=val) for c_idx, _hdr, val in chosen
                ]
                updated_headers = {hdr: val for _c_idx, hdr, val in chosen}
                entry = {
                    "sample_code": clean_code,
                    "sheet_name": sheet_name,
                    "excel_row": row_idx + 1,
                    "updated_fields": updated_headers,
                    "applied_fields": dict(updated_headers),
                }
                details_by_code[clean_code] = entry
                if updated_headers:
                    verification_plan[clean_code] = entry
                sheet_cells.extend(delta_updates)
            if sheet_cells:
                planned_cells[sheet_name] = sheet_cells
        return (
            planned_cells,
            details_by_code,
            verification_plan,
            all_conflicts,
            all_remote_newer,
            safe_push_count,
        )

    def _verify_batch_live(
        self,
        db: Any,
        verification_plan: Dict[str, Dict[str, Any]],
        mismatches: Optional[List[str]] = None,
    ) -> bool:
        issues = mismatches if mismatches is not None else []
        all_ok = True
        verifies_by_sheet: Dict[str, Dict[str, Any]] = {}
        for entry in verification_plan.values():
            sheet_name = entry["sheet_name"]
            if sheet_name not in verifies_by_sheet:
                verifies_by_sheet[sheet_name] = db.read_sheet_live(sheet_name)
            live = verifies_by_sheet[sheet_name]
            headers = list(live.get("headers") or [])
            fmt_grid = list(live.get("formatted_grid") or [])
            code_col = _find_header_index(headers, ("编号", "菌株编号", "sample_code"))
            matched = next(
                (
                    row
                    for row in fmt_grid[1:]
                    if code_col is not None
                    and code_col < len(row)
                    and str(row[code_col]).strip().upper() == entry["sample_code"]
                ),
                None,
            )
            if matched is None:
                all_ok = False
                if len(issues) < 20:
                    issues.append(f"{entry['sample_code']}: 远端未找到对应行")
                continue
            for hdr_name, expected in entry["updated_fields"].items():
                h_idx = _find_header_index(headers, (hdr_name,))
                got = (
                    str(matched[h_idx]).strip()
                    if h_idx is not None and h_idx < len(matched)
                    else ""
                )
                if not _values_match_after_roundtrip(hdr_name, expected, got):
                    all_ok = False
                    if len(issues) < 20:
                        issues.append(
                            f"{entry['sample_code']} 列「{hdr_name}」: 期望 {expected!r}，实际 {got!r}"
                        )
                    break
        return all_ok

    def _verify_batch_export(
        self,
        config: Dict[str, Any],
        verification_plan: Dict[str, Dict[str, Any]],
        mismatches: Optional[List[str]] = None,
    ) -> bool:
        issues = mismatches if mismatches is not None else []
        all_ok = True
        post_sheets = self.connector._export_sheets_with_browser(config, force_refresh=True)
        sheet_map = {meta.title.strip(): ds for meta, ds in post_sheets}
        for entry in verification_plan.values():
            ds = sheet_map.get(entry["sheet_name"])
            if ds is None:
                all_ok = False
                if len(issues) < 20:
                    issues.append(f"{entry['sheet_name']}: 导出结果缺少该工作表")
                continue
            c_idx = _find_header_index(ds.headers, ("编号", "菌株编号", "sample_code"))
            matched = next(
                (
                    row
                    for row in ds.rows
                    if c_idx is not None
                    and c_idx < len(row)
                    and str(row[c_idx]).strip().upper() == entry["sample_code"]
                ),
                None,
            )
            if matched is None:
                all_ok = False
                if len(issues) < 20:
                    issues.append(f"{entry['sample_code']}: 导出结果未找到对应行")
                continue
            for hdr_name, expected in entry["updated_fields"].items():
                h_idx = _find_header_index(ds.headers, (hdr_name,))
                got = (
                    str(matched[h_idx]).strip()
                    if h_idx is not None and h_idx < len(matched)
                    else ""
                )
                if not _values_match_after_roundtrip(hdr_name, expected, got):
                    all_ok = False
                    if len(issues) < 20:
                        issues.append(
                            f"{entry['sample_code']} 列「{hdr_name}」: 期望 {expected!r}，实际 {got!r}"
                        )
                    break
        return all_ok

    def _prepare_batch_update_records(
        self,
        records: List[Dict[str, Any]],
    ) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
        """校验并规范化批量回写记录，返回 (有效记录列表, 失败编号列表, 错误摘要列表)。"""
        failed_codes: List[str] = []
        failure_messages: List[str] = []
        prepared: List[Dict[str, Any]] = []
        for raw_item in records:
            clean_code = str(raw_item.get("sample_code") or "").strip().upper()
            base_sheet = str(raw_item.get("sheet_name") or "").strip()
            target_sheet = self.sheet_name_overrides.get(base_sheet, base_sheet)
            if not clean_code or not target_sheet:
                failed_codes.append(clean_code)
                failure_messages.append("目标分表或菌株编号为空")
                continue
            raw_updates = raw_item.get("updates") or {}
            if not isinstance(raw_updates, dict):
                failed_codes.append(clean_code)
                failure_messages.append("字段载荷格式错误")
                continue
            updates = _normalize_update_values(
                {
                    str(k).strip(): ("" if v is None else str(v).strip())
                    for k, v in raw_updates.items()
                    if str(k).strip()
                }
            )
            code_prefix_match = re.match(r"^([A-Z]{4}|ZJ)", clean_code)
            derived_genus = code_prefix_match.group(1) if code_prefix_match else ""
            fmt_res = validate_preservation_field_updates(updates, genus_code=derived_genus)
            if not fmt_res["ok"]:
                failed_codes.append(clean_code)
                failure_messages.append(f"{clean_code}: {'; '.join(fmt_res['errors'][:2])}")
                continue
            expected_row = raw_item.get("expected_excel_row")
            raw_baseline = raw_item.get("baseline_fields")
            baseline_fields = (
                {str(k): ("" if v is None else str(v).strip()) for k, v in raw_baseline.items()}
                if isinstance(raw_baseline, dict) and raw_baseline
                else None
            )
            prepared.append(
                {
                    "sample_code": clean_code,
                    "sheet_name": target_sheet,
                    "updates": updates,
                    "expected_excel_row": int(expected_row) if expected_row else None,
                    "baseline_fields": baseline_fields,
                }
            )
        return prepared, failed_codes, failure_messages

    @staticmethod
    def _build_batch_update_message(
        *,
        synced_count: int,
        changed_count: int,
        failed_codes: List[str],
        failure_messages: List[str],
        remote_newer_count: int,
        skipped_conflicts_count: int,
    ) -> str:
        remote_newer_note = (
            f"（已自动保留远端他人新增修改 {remote_newer_count} 处未覆盖）"
            if remote_newer_count > 0
            else ""
        )
        skipped_conflict_note = (
            f"（已跳过 {skipped_conflicts_count} 处冲突字段）"
            if skipped_conflicts_count > 0
            else ""
        )
        if failed_codes:
            message = (
                f"已处理 {synced_count} 条台账记录"
                f"（{changed_count} 条发生字段变更，{len(failed_codes)} 条失败）"
                f"{remote_newer_note}{skipped_conflict_note}"
            )
        elif changed_count == 0:
            message = (
                f"在线表格已与本地一致，未发现需要回写的字段变更"
                f"（核对 {synced_count} 条）{remote_newer_note}{skipped_conflict_note}"
            )
        else:
            message = (
                f"已回写 {changed_count} 条台账记录"
                f"（核对 {synced_count} 条，{len(failed_codes)} 条失败）"
                f"{remote_newer_note}{skipped_conflict_note}"
            )
        if failure_messages:
            message += f"：{'; '.join(failure_messages[:3])}"
        return message

    def update_strain_fields_batch_remote(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        *,
        records: List[Dict[str, Any]],
        verify_after_write: bool = True,
        force_overwrite: bool = False,
        skip_conflicts: bool = False,
    ) -> RemoteWriteResult:
        """在同一浏览器会话内按三方基线批量差量回写台账记录，冲突默认拦截，写后统一回读核验。"""
        del secrets
        if not records:
            return RemoteWriteResult(ok=True, verified=True, message="没有需要回写远端的台账变更。")

        prepared, failed_codes, failure_messages = self._prepare_batch_update_records(records)
        if not prepared:
            return RemoteWriteResult(
                ok=False,
                failed_codes=failed_codes,
                message="; ".join(failure_messages[:3]) or "没有可写回的有效记录。",
                details={"records": {}},
            )
        login_err = self._check_login_if_live(config)
        if login_err:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[p["sample_code"] for p in prepared],
                message=login_err,
                details={"error_code": "login_required"},
            )

        records_by_sheet: Dict[str, List[Dict[str, Any]]] = {}
        for item in prepared:
            records_by_sheet.setdefault(item["sheet_name"], []).append(item)
        details_by_code: Dict[str, Dict[str, Any]] = {}
        verification_plan: Dict[str, Dict[str, Any]] = {}
        conflicts: List[Dict[str, Any]] = []
        remote_newer_skipped: List[Dict[str, Any]] = []
        safe_push_count = 0
        any_write = False
        live_verified_ok = False
        live_mismatches: List[str] = []
        export_mismatches: List[str] = []
        try:
            with self._open_session(config, scoped_sheets=set(records_by_sheet)) as db:
                (
                    planned_cells,
                    details_by_code,
                    verification_plan,
                    conflicts,
                    remote_newer_skipped,
                    safe_push_count,
                ) = self._plan_batch_field_updates(
                    db,
                    records_by_sheet,
                    failed_codes,
                    failure_messages,
                    force_overwrite=force_overwrite,
                    skip_conflicts=skip_conflicts,
                )
                if conflicts and not force_overwrite and not skip_conflicts:
                    sample_codes_hit = sorted({str(c["sample_code"]) for c in conflicts})
                    preview_txt = "；".join(
                        f"{c['sample_code']}·{c['field']}（本地 {c['local'] or '空'} vs 远端 {c['remote'] or '空'}）"
                        for c in conflicts[:3]
                    )
                    return RemoteWriteResult(
                        ok=False,
                        verified=False,
                        failed_codes=sample_codes_hit,
                        message=(
                            f"检测到 {len(conflicts)} 处字段存在远端冲突，已中止本次写入以防误覆盖：{preview_txt}"
                        ),
                        details={
                            "error_code": "remote_conflict",
                            "conflict": True,
                            "conflicts": conflicts[:50],
                            "conflict_count": len(conflicts),
                            "remote_newer_skipped": remote_newer_skipped[:50],
                            "remote_newer_skipped_count": len(remote_newer_skipped),
                            "safe_push_count": safe_push_count,
                            "records": details_by_code,
                        },
                    )

                if planned_cells:
                    any_write = True
                    if hasattr(db, "mark_pre_mutation_state"):
                        db.mark_pre_mutation_state()
                    for sheet_name, cell_updates in planned_cells.items():
                        write_res = db.batch_set_cells(sheet_name, cell_updates)
                        if not write_res.ok:
                            raise RuntimeError(write_res.error or "批量更新远端单元格失败")
                    mutated_cells = sum(len(updates) for updates in planned_cells.values())
                    save_timeout = max(
                        20.0,
                        min(90.0, 15.0 + float(mutated_cells) / 60.0),
                    )
                    save_state = db.wait_until_saved(timeout_sec=save_timeout)
                    if not save_state.get("saved"):
                        logger.warning("批量字段写入等待保存确认未通过: %s", save_state)
                    if (
                        save_state.get("saved")
                        and not save_state.get("network_error")
                        and verify_after_write
                        and verification_plan
                    ):
                        live_verified_ok = self._verify_batch_live(
                            db, verification_plan, live_mismatches
                        )
        except Exception as exc:
            logger.error("远端批量字段更新失败: %s", exc)
            return RemoteWriteResult(
                ok=False,
                failed_codes=[p["sample_code"] for p in prepared],
                message=f"远端批量字段更新失败: {exc}",
                details={"error_code": "write_failed", "records": details_by_code},
            )

        synced_codes = [
            code for code in details_by_code if code not in set(failed_codes)
        ]
        changed_count = len(verification_plan)
        unchanged_count = max(0, len(synced_codes) - changed_count)
        verified = False
        verify_channel = "skipped"
        if verify_after_write and verification_plan:
            if live_verified_ok:
                verified = True
                verify_channel = "live_session"
            else:
                try:
                    cross_ok = self._verify_batch_export(
                        config, verification_plan, export_mismatches
                    )
                    verified = cross_ok
                    verify_channel = "export_verify" if cross_ok else "failed"
                except Exception as exc:
                    failure_messages.append(f"跨会话回读核验失败: {exc}")
        elif verify_after_write and not verification_plan:
            verified = True
            verify_channel = "noop"

        ok = not failed_codes
        if ok and verify_after_write and not verified:
            mismatch_lines = export_mismatches or live_mismatches
            detail = (
                f"：{'; '.join(mismatch_lines[:2])}"
                if mismatch_lines
                else "，请检查在线表保存状态"
            )
            failure_messages.append(f"远端写入后回读核验未通过{detail}")
        if ok:
            self._invalidate_cache_quietly(config)
        message = self._build_batch_update_message(
            synced_count=len(synced_codes),
            changed_count=changed_count,
            failed_codes=failed_codes,
            failure_messages=failure_messages,
            remote_newer_count=len(remote_newer_skipped),
            skipped_conflicts_count=len(conflicts) if skip_conflicts else 0,
        )
        return RemoteWriteResult(
            ok=ok,
            verified=verified,
            synced_codes=synced_codes,
            failed_codes=failed_codes,
            message=message,
            details={
                "conflict": False,
                "conflicts": conflicts[:50] if skip_conflicts else [],
                "conflict_count": len(conflicts) if skip_conflicts else 0,
                "remote_newer_skipped": remote_newer_skipped[:50],
                "remote_newer_skipped_count": len(remote_newer_skipped),
                "safe_push_count": safe_push_count,
                "records": details_by_code,
                "excel_rows": {c: e["excel_row"] for c, e in details_by_code.items()},
                "updated_fields": {c: e["updated_fields"] for c, e in details_by_code.items()},
                "verify_channel": verify_channel,
                "verify_mismatches": export_mismatches or live_mismatches,
                "any_write": any_write,
                "changed_count": changed_count,
                "unchanged_count": unchanged_count,
                "checked_count": len(synced_codes),
                "failure_messages": failure_messages,
            },
        )

    def _prepare_clear_items_by_sheet(
        self,
        items: Sequence[Dict[str, Any]],
        scoped_sheets: Optional[Sequence[str]],
    ) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, str]]]:
        scoped_set = (
            {str(s).strip() for s in scoped_sheets if str(s).strip()}
            if scoped_sheets is not None
            else None
        )
        allowed = self._effective_allowed_sheets(scoped_set)
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        failed: List[Dict[str, str]] = []

        for raw_item in items:
            code = str(raw_item.get("sample_code") or "").strip().upper()
            target_sheet = _resolve_clear_target_sheet(raw_item, self.sheet_name_overrides)
            if not code:
                failed.append(
                    {
                        "sample_code": code,
                        "sheet_name": target_sheet,
                        "reason": "缺少菌株编号 sample_code，无法定位远端行。",
                    }
                )
                continue
            if not target_sheet:
                failed.append(
                    {
                        "sample_code": code,
                        "sheet_name": target_sheet,
                        "reason": "缺少目标工作表名或属码，无法定位远端工作表。",
                    }
                )
                continue
            if (allowed is not None and target_sheet not in allowed) or (
                scoped_set is not None and target_sheet not in scoped_set
            ):
                failed.append(
                    {
                        "sample_code": code,
                        "sheet_name": target_sheet,
                        "reason": f"目标工作表「{target_sheet}」不在允许白名单内，已拒绝远端清理。",
                    }
                )
                continue
            grouped.setdefault(target_sheet, []).append(
                {
                    "sample_code": code,
                    "sheet_name": target_sheet,
                    "remote_row_index": (
                        raw_item.get("remote_row_index")
                        if raw_item.get("remote_row_index") is not None
                        else raw_item.get("remoteExcelRow")
                    ),
                }
            )
        return grouped, failed

    def _clear_sheet_group(
        self,
        db: Any,
        target_sheet: str,
        sheet_items: List[Dict[str, Any]],
        available_titles: Set[str],
    ) -> Tuple[List[Dict[str, Any]], List[str], List[Dict[str, str]], List[CellUpdate]]:
        """按分表聚合单次 batch_set_cells 原子清空业务列（保留保存位置列）并捕获回滚快照。"""
        pending_verify: List[Dict[str, Any]] = []
        skipped_not_found: List[str] = []
        failed: List[Dict[str, str]] = []
        rollback_updates: List[CellUpdate] = []

        if target_sheet not in available_titles:
            for item in sheet_items:
                failed.append(
                    {
                        "sample_code": item["sample_code"],
                        "sheet_name": target_sheet,
                        "reason": f"远端未找到工作表「{target_sheet}」。",
                    }
                )
            return pending_verify, skipped_not_found, failed, rollback_updates

        live = db.read_sheet_live(target_sheet)
        if live.get("truncated"):
            for item in sheet_items:
                failed.append(
                    {
                        "sample_code": item["sample_code"],
                        "sheet_name": target_sheet,
                        "reason": f"工作表「{target_sheet}」行数超过单次扫描上限，已安全中止清理。",
                    }
                )
            return pending_verify, skipped_not_found, failed, rollback_updates

        headers = list(live.get("headers") or [])
        fmt_grid = list(live.get("formatted_grid") or [])
        code_col_idx = _find_header_index(headers, ("编号", "菌株编号", "sample_code"))
        loc_col_idx = _find_header_index(headers, ("保存位置", "位置", "location"))
        if code_col_idx is None:
            for item in sheet_items:
                failed.append(
                    {
                        "sample_code": item["sample_code"],
                        "sheet_name": target_sheet,
                        "reason": f"工作表「{target_sheet}」缺少编号列。",
                    }
                )
            return pending_verify, skipped_not_found, failed, rollback_updates

        clear_updates: List[CellUpdate] = []
        staged_pending: List[Dict[str, Any]] = []
        for item in sheet_items:
            code = item["sample_code"]
            row_idx = _locate_row_index_for_clear(
                fmt_grid,
                code_col_idx,
                code,
                item.get("remote_row_index"),
            )
            if row_idx is None:
                skipped_not_found.append(code)
                continue
            target_row = fmt_grid[row_idx]
            loc_val = (
                str(target_row[loc_col_idx]).strip().upper()
                if loc_col_idx is not None and loc_col_idx < len(target_row)
                else ""
            )
            max_col = max(len(headers) - 1, len(target_row) - 1, len(STANDARD_PRESERVATION_HEADERS) - 1)
            for col_idx in range(max_col + 1):
                if loc_col_idx is not None and col_idx == loc_col_idx:
                    continue
                prev_val = str(target_row[col_idx]) if col_idx < len(target_row) else ""
                if prev_val != "":
                    clear_updates.append(CellUpdate(row=row_idx, col=col_idx, value=None))
                    rollback_updates.append(CellUpdate(row=row_idx, col=col_idx, value=prev_val))
            staged_pending.append(
                {
                    "sample_code": code,
                    "sheet_name": target_sheet,
                    "row_idx": row_idx,
                    "loc_val": loc_val,
                }
            )

        if not staged_pending:
            return pending_verify, skipped_not_found, failed, rollback_updates

        if clear_updates:
            res = db.batch_set_cells(target_sheet, clear_updates)
            if not res.ok:
                err_msg = res.error or f"清空「{target_sheet}」业务列失败"
                for item in staged_pending:
                    failed.append(
                        {
                            "sample_code": item["sample_code"],
                            "sheet_name": target_sheet,
                            "reason": err_msg,
                        }
                    )
                return pending_verify, skipped_not_found, failed, []

        pending_verify.extend(staged_pending)
        return pending_verify, skipped_not_found, failed, rollback_updates

    def _is_cleared_item_verified_in_rows(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[Any]],
        item: Dict[str, Any],
        *,
        row_offset_base: int,
    ) -> Tuple[bool, Optional[str]]:
        header_list = list(headers)
        code = item["sample_code"]
        target_sheet = item["sheet_name"]
        loc_val = str(item.get("loc_val") or "").strip().upper()
        c_idx = _find_header_index(header_list, ("编号", "菌株编号", "sample_code"))
        if c_idx is None:
            return False, f"工作表「{target_sheet}」缺少编号列。"
        still_present = any(
            c_idx < len(r) and str(r[c_idx]).strip().upper() == code
            for r in rows
        )
        if still_present:
            return False, f"核对发现「{target_sheet}」中编号 {code} 所在行未完成清空。"

        p_idx = _find_header_index(header_list, ("保存位置", "位置", "location"))
        row_idx_zero = item.get("row_idx")
        if isinstance(row_idx_zero, int):
            rel_idx = row_idx_zero - row_offset_base
            if 0 <= rel_idx < len(rows):
                cand_row = rows[rel_idx]
                cand_loc = (
                    str(cand_row[p_idx]).strip().upper()
                    if p_idx is not None and p_idx < len(cand_row)
                    else ""
                )
                if (not loc_val or cand_loc == loc_val) and not _is_cleared_grid_row_clean(
                    cand_row, loc_col_idx=p_idx, total_cols=len(header_list)
                ):
                    return False, f"核对发现「{target_sheet}」中 {code} 原所在行仍残留非空业务列。"

        if loc_val and p_idx is not None:
            matching_loc_rows = [
                r for r in rows
                if p_idx < len(r) and str(r[p_idx]).strip().upper() == loc_val
            ]
            if len(matching_loc_rows) == 1 and not _is_cleared_grid_row_clean(
                matching_loc_rows[0], loc_col_idx=p_idx, total_cols=len(header_list)
            ):
                return False, f"核对发现「{target_sheet}」保存位置 {loc_val} 所在行仍残留未清空业务字段。"

        return True, None

    def _verify_live_cleared_rows(
        self,
        db: Any,
        pending_verify: List[Dict[str, Any]],
    ) -> Tuple[List[str], List[Dict[str, str]]]:
        live_by_sheet: Dict[str, Dict[str, Any]] = {}
        cleared_codes: List[str] = []
        failed: List[Dict[str, str]] = []
        for item in pending_verify:
            sheet_name = item["sheet_name"]
            if sheet_name not in live_by_sheet:
                live_by_sheet[sheet_name] = db.read_sheet_live(sheet_name)
            live = live_by_sheet[sheet_name]
            headers = list(live.get("headers") or [])
            fmt_grid = list(live.get("formatted_grid") or [])
            ok_row, err_reason = self._is_cleared_item_verified_in_rows(
                headers, fmt_grid[1:] if len(fmt_grid) > 1 else [], item, row_offset_base=1
            )
            if ok_row:
                cleared_codes.append(item["sample_code"])
            else:
                failed.append(
                    {
                        "sample_code": item["sample_code"],
                        "sheet_name": sheet_name,
                        "reason": err_reason or "同会话清零核对失败",
                    }
                )
        return cleared_codes, failed

    def _verify_cleared_rows_export(
        self,
        config: Dict[str, Any],
        pending_verify: List[Dict[str, Any]],
    ) -> Tuple[List[str], List[Dict[str, str]]]:
        if not pending_verify:
            return [], []
        try:
            post_sheets = self.connector._export_sheets_with_browser(config, force_refresh=True)
        except Exception as exc:
            err_msg = f"已执行清空但跨会话导出回读验证失败: {exc}"
            return [], [
                {
                    "sample_code": item["sample_code"],
                    "sheet_name": item["sheet_name"],
                    "reason": err_msg,
                }
                for item in pending_verify
            ]

        sheet_map = {meta.title.strip(): ds for meta, ds in post_sheets}
        cleared_codes: List[str] = []
        failed: List[Dict[str, str]] = []
        for item in pending_verify:
            code = item["sample_code"]
            target_sheet = item["sheet_name"]
            ds = sheet_map.get(target_sheet)
            if ds is None:
                failed.append(
                    {
                        "sample_code": code,
                        "sheet_name": target_sheet,
                        "reason": f"跨会话导出未找到工作表「{target_sheet}」。",
                    }
                )
                continue
            ok_row, err_reason = self._is_cleared_item_verified_in_rows(
                ds.headers, ds.rows, item, row_offset_base=1
            )
            if ok_row:
                cleared_codes.append(code)
            else:
                failed.append(
                    {
                        "sample_code": code,
                        "sheet_name": target_sheet,
                        "reason": err_reason
                        or f"跨会话导出核对发现「{target_sheet}」中编号 {code} 所在行未完成清空。",
                    }
                )
        return cleared_codes, failed

    def clear_strain_rows_remote(
        self,
        config: Dict[str, Any],
        items: Sequence[Dict[str, Any]],
        *,
        scoped_sheets: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """按主键重定位并按分表批量清空远端行业务列（保留保存位置列与预铺模板行，严禁 delete_rows）。"""
        if not items:
            return {
                "cleared_codes": [],
                "skipped_not_found": [],
                "failed": [],
                "verified": True,
            }

        login_err = self._check_login_if_live(config)
        if login_err:
            return {
                "cleared_codes": [],
                "skipped_not_found": [],
                "failed": [
                    {
                        "sample_code": str(it.get("sample_code") or "").strip().upper(),
                        "sheet_name": _resolve_clear_target_sheet(it, self.sheet_name_overrides),
                        "reason": login_err,
                    }
                    for it in items
                ],
                "verified": False,
            }

        grouped, failed = self._prepare_clear_items_by_sheet(items, scoped_sheets)
        if not grouped:
            return {
                "cleared_codes": [],
                "skipped_not_found": [],
                "failed": failed,
                "verified": len(failed) == 0,
            }

        pending_verify: List[Dict[str, Any]] = []
        skipped_not_found: List[str] = []
        rollback_batches: List[Tuple[str, List[Dict[str, Any]], List[CellUpdate]]] = []
        live_verified_cleared: Optional[List[str]] = None

        try:
            with self._open_session(config, scoped_sheets=set(grouped.keys())) as db:
                available_titles = {s["title"] for s in db.list_sheets_live()}
                if hasattr(db, "mark_pre_mutation_state"):
                    db.mark_pre_mutation_state()
                for target_sheet, sheet_items in grouped.items():
                    pv, snf, grp_failed, rb_updates = self._clear_sheet_group(
                        db, target_sheet, sheet_items, available_titles
                    )
                    if grp_failed and rollback_batches:
                        rb_codes, rb_failed = self._rollback_dispatched_sheets(db, rollback_batches)
                        if not rb_failed and rb_codes:
                            rb_set = set(rb_codes)
                            pending_verify = [p for p in pending_verify if p["sample_code"] not in rb_set]
                            for rolled_code in rb_codes:
                                failed.append(
                                    {
                                        "sample_code": rolled_code,
                                        "sheet_name": target_sheet,
                                        "reason": "后续分表清空失败，已自动回滚前序分表清理操作。",
                                    }
                                )
                    elif pv and rb_updates:
                        rollback_batches.append((target_sheet, pv, rb_updates))
                    pending_verify.extend(pv)
                    skipped_not_found.extend(snf)
                    failed.extend(grp_failed)
                if pending_verify:
                    save_state = db.wait_until_saved(timeout_sec=12.0)
                    if not save_state.get("saved"):
                        logger.warning("远端行清理后等待保存超时，将通过跨会话导出复核: %s", save_state)
                    else:
                        lv_cleared, lv_failed = self._verify_live_cleared_rows(db, pending_verify)
                        if not lv_failed:
                            live_verified_cleared = lv_cleared
        except Exception as exc:
            logger.error("远端行清理会话异常: %s", exc)
            processed_codes = (
                {p["sample_code"] for p in pending_verify}
                | set(skipped_not_found)
                | {f["sample_code"] for f in failed}
            )
            for target_sheet, sheet_items in grouped.items():
                for item in sheet_items:
                    if item["sample_code"] not in processed_codes:
                        failed.append(
                            {
                                "sample_code": item["sample_code"],
                                "sheet_name": target_sheet,
                                "reason": f"远端行清理异常: {exc}",
                            }
                        )
            if not pending_verify:
                return {
                    "cleared_codes": [],
                    "skipped_not_found": skipped_not_found,
                    "failed": failed,
                    "verified": False,
                }

        if live_verified_cleared is not None:
            self._invalidate_cache_quietly(config)
            return {
                "cleared_codes": live_verified_cleared,
                "skipped_not_found": skipped_not_found,
                "failed": failed,
                "verified": len(failed) == 0,
                "verify_channel": "live_session",
            }

        cleared_codes, verify_failed = self._verify_cleared_rows_export(config, pending_verify)
        failed.extend(verify_failed)
        return {
            "cleared_codes": cleared_codes,
            "skipped_not_found": skipped_not_found,
            "failed": failed,
            "verified": len(failed) == 0,
            "verify_channel": "export_verify",
        }

    @staticmethod
    def _migrate_single_phage_sheet_storage_titer(
        db: TencentDocsSheetDBSession,
        sheet_name: str,
        *,
        copy_from_max_titer: bool = True,
    ) -> Dict[str, Any]:
        """在单个噬菌体分表的「最高扩增效价」右侧幂等插入「入库效价」列，并按需复制原列非空值。"""
        live = db.read_sheet_live(sheet_name, max_rows=2000)
        headers = [str(h or "").strip() for h in (live.get("headers") or [])]
        if any(h == "入库效价" for h in headers):
            return {"status": "skipped", "reason": "already_exists", "sheet": sheet_name}

        max_col = _find_header_index(headers, ("最高扩增效价", "最高效价"))
        if max_col is None:
            return {"status": "skipped", "reason": "missing_max_titer_header", "sheet": sheet_name}

        insert_col = max_col + 1
        fmt_grid = list(live.get("formatted_grid") or [])

        # 先在最高扩增效价右侧插入 1 列
        ins_res = db.insert_cols(sheet_name, insert_col, count=1)
        if not ins_res.ok:
            return {
                "status": "failed",
                "reason": ins_res.error or f"在分表「{sheet_name}」插入列失败",
                "sheet": sheet_name,
            }

        updates: List[CellUpdate] = [CellUpdate(row=0, col=insert_col, value="入库效价")]
        copied_rows = 0
        if copy_from_max_titer:
            row_count = len(fmt_grid)
            for r_idx in range(1, row_count):
                fmt_val = (
                    fmt_grid[r_idx][max_col]
                    if r_idx < len(fmt_grid) and max_col < len(fmt_grid[r_idx])
                    else ""
                )
                fmt_text = "" if fmt_val is None else str(fmt_val).strip()
                if fmt_text:
                    # 始终写入科学计数法展示文本（如 3.40E+11），避免 12 位长整数被腾讯文档强转为纯文本 '@'
                    updates.append(CellUpdate(row=r_idx, col=insert_col, value=fmt_text))
                    copied_rows += 1

        write_res = db.batch_set_cells(sheet_name, updates)
        if not write_res.ok:
            return {
                "status": "failed",
                "reason": write_res.error or f"写入分表「{sheet_name}」入库效价列失败",
                "sheet": sheet_name,
            }
        return {
            "status": "migrated",
            "sheet": sheet_name,
            "inserted_col_index": insert_col,
            "copied_rows": copied_rows,
        }

    def insert_phage_storage_titer_column(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        *,
        target_sheets: Optional[Sequence[str]] = None,
        copy_from_max_titer: bool = True,
    ) -> Dict[str, Any]:
        """批量在远端噬菌体入库表的业务分表中插入「入库效价」列（位于「最高扩增效价」右侧）并可选复制原值。"""
        del secrets
        login_err = self._check_login_if_live(config)
        if login_err:
            return {"ok": False, "error_code": "login_required", "message": login_err}

        migrated_sheets: List[str] = []
        skipped_sheets: List[str] = []
        failed_sheets: List[Dict[str, str]] = []
        details: Dict[str, Any] = {}

        scoped_set = (
            {str(s).strip() for s in target_sheets if str(s).strip()}
            if target_sheets is not None
            else None
        )
        try:
            with self._open_session(config, scoped_sheets=scoped_set) as db:
                all_meta = db.list_sheets_live()
                candidate_titles = [
                    str(s.get("title") or "").strip()
                    for s in all_meta
                    if str(s.get("title") or "").strip()
                ]
                if scoped_set is not None:
                    work_sheets = [t for t in candidate_titles if t in scoped_set]
                else:
                    work_sheets = [t for t in candidate_titles if t != "编码汇总"]

                if hasattr(db, "mark_pre_mutation_state"):
                    db.mark_pre_mutation_state()

                for sheet_name in work_sheets:
                    outcome = self._migrate_single_phage_sheet_storage_titer(
                        db,
                        sheet_name,
                        copy_from_max_titer=copy_from_max_titer,
                    )
                    details[sheet_name] = outcome
                    st = outcome.get("status")
                    if st == "migrated":
                        migrated_sheets.append(sheet_name)
                    elif st == "skipped":
                        skipped_sheets.append(sheet_name)
                    else:
                        failed_sheets.append(
                            {"sheet": sheet_name, "reason": str(outcome.get("reason") or "未知错误")}
                        )

                if migrated_sheets:
                    save_state = db.wait_until_saved(timeout_sec=15.0)
                    details["save_state"] = save_state
        except Exception as exc:
            logger.error("远端插入入库效价列异常: %s", exc)
            return {
                "ok": False,
                "error_code": "write_failed",
                "message": f"远端插入入库效价列失败: {exc}",
                "migrated_sheets": migrated_sheets,
                "skipped_sheets": skipped_sheets,
                "failed_sheets": failed_sheets,
                "details": details,
            }

        if migrated_sheets:
            self._invalidate_cache_quietly(config)
        return {
            "ok": len(failed_sheets) == 0,
            "migrated_sheets": migrated_sheets,
            "skipped_sheets": skipped_sheets,
            "failed_sheets": failed_sheets,
            "details": details,
        }
