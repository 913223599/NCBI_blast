# -*- coding: utf-8 -*-
"""
Biobank 连接器配置管理、ETL 归一化映射、差异预览与原子提交管线 (BiobankSyncPipeline)。

职责：
- `biobank_connectors` CRUD，新建/更新时自动剥离密码/Token 字段写入 `BiobankSecretStore`；
- 将 `TabularDataset` 归一化为 `strain_records` (`records` 表) 或 `matching_assays` (`phage_host_assays` 表)，
  支持 `long_table` 与 `wide_matrix` 两种宿主谱布局；
- 支持 `keep_local` / `overwrite_remote` / `append_only` 三种冲突解决策略；
- 每次 `commit_sync` 自动保存本地快照 JSON 并记录 `biobank_sync_runs` 审计记录。
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from src.backend.strain_db import StrainDBManager

from .connectors.base import TabularDataset
from .connectors.plugin_manager import ConnectorPluginManager
from .freezer_binding import load_freezers_rows, reconcile_freezer_occupancy
from .matching_analytics import SPOT_GRADE_TO_SCORE, parse_compact_grade, resolve_pair_consensus
from .schema import ensure_biobank_schema
from .secret_store import BiobankSecretStore
from .strain_sheet_normalizer import (
    ALL_MATCHING_SHEETS_ID,
    ALL_STRAIN_SHEETS_ID,
    SOURCE_SHEET_COLUMN,
    compute_normalized_fingerprint,
    is_empty_shell_strain_record,
    is_matching_matrix_grid,
    is_strain_record_changed,
    merge_strain_metadata,
    normalize_strain_rows_detailed,
)
from .sync_conflict_guard import (
    extract_strain_baseline_fields,
    has_unsynced_local_strain_changes,
    is_local_assay_dirty,
    merge_three_way_strain_pull,
    read_baseline_fields_from_meta,
)

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DB_PATH = _PROJECT_ROOT / "database" / "strain.db"
DEFAULT_SNAPSHOTS_DIR = _PROJECT_ROOT / "storage" / "biobank" / "snapshots"

_FALLBACK_SECRET_KEYS = frozenset(
    {
        "client_secret",
        "app_secret",
        "access_token",
        "refresh_token",
        "open_id",
        "api_key",
        "token",
        "password",
    }
)

_ASSAY_LONG_ALIASES: Dict[str, Tuple[str, ...]] = {
    "phage_code": ("phage_code", "噬菌体编号"),
    "phage_name": ("phage_name", "phage", "噬菌体", "噬菌体名称"),
    "host_code": ("host_code", "宿主菌编号", "宿主编号"),
    "host_name": ("host_name", "host", "宿主菌名称", "宿主名称", "宿主菌", "宿主"),
    "host_species": ("host_species", "宿主物种", "species"),
    "assay_type": ("assay_type", "method", "测定方法", "方法"),
    "spot_grade": ("spot_grade", "grade", "点滴等级", "点滴法等级", "裂解等级", "等级", "斑型"),
    "lysis_score": ("lysis_score", "score", "裂解评分", "裂解评分(0-5)", "裂解评分(0-4)", "评分"),
    "eop": ("eop", "效率", "成斑率"),
    "plaque_diameter_mm": ("plaque_diameter_mm", "plaque_mm", "噬斑直径(mm)", "噬斑直径"),
    "halo_diameter_mm": ("halo_diameter_mm", "halo_mm", "晕环直径(mm)", "晕环直径"),
    "moi": ("moi",),
    "replicate_index": ("replicate_index", "复孔序号", "复孔"),
    "assay_date": ("assay_date", "date", "测定日期", "日期"),
    "operator": ("operator", "操作员"),
    "notes": ("notes", "remark", "备注"),
    "panel_name": ("panel_name", "所属面板", "面板"),
    "phenotype_flags": ("phenotype_flags", "表型标记", "形态标记", "晕环/混浊"),
    "read_timepoint": ("read_timepoint", "读板时点", "培养时长", "观测时点"),
}

_SPOT_GRADE_SCORES: Dict[str, int] = {
    **SPOT_GRADE_TO_SCORE,
    "3+": SPOT_GRADE_TO_SCORE["+++"],
    "2+": SPOT_GRADE_TO_SCORE["++"],
    "1+": SPOT_GRADE_TO_SCORE["+"],
}


def _to_float_or_none(value: Any) -> Optional[float]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int_or_none(value: Any) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _build_col_index(
    headers: List[str],
    mapping: Optional[Dict[str, Any]],
    aliases: Dict[str, Tuple[str, ...]],
) -> Dict[str, int]:
    header_lower = {h.strip().lower(): idx for idx, h in enumerate(headers) if h.strip()}
    resolved: Dict[str, int] = {}
    user_map = mapping or {}

    for target_key, alias_list in aliases.items():
        if target_key in user_map and user_map[target_key] not in (None, ""):
            mapped = user_map[target_key]
            if isinstance(mapped, int) and 0 <= mapped < len(headers):
                resolved[target_key] = mapped
                continue
            mapped_str = str(mapped).strip().lower()
            if mapped_str in header_lower:
                resolved[target_key] = header_lower[mapped_str]
                continue
        for alias in alias_list:
            if alias.lower() in header_lower:
                resolved[target_key] = header_lower[alias.lower()]
                break
    return resolved


def _cell(row: List[Any], idx: Optional[int]) -> str:
    if idx is None or idx < 0 or idx >= len(row):
        return ""
    val = row[idx]
    return "" if val is None else str(val).strip()


def _parse_phenotype_flags(raw_val: str) -> Tuple[bool, bool]:
    """解析独立表型标记列（如 'H' / 'T' / 'H,T' / 'H/T' / '晕环,混浊'）。"""
    text = (raw_val or "").strip()
    if not text:
        return False, False
    tokens = [
        tok.strip().upper()
        for tok in text.replace("，", ",").replace("；", ",").replace(";", ",").replace("/", ",").replace("|", ",").replace(" ", ",").split(",")
        if tok.strip()
    ]
    has_halo = any(tok in {"H", "HALO", "晕环", "有晕环"} for tok in tokens)
    is_turbid = any(tok in {"T", "TURBID", "混浊", "浑浊", "中心混浊", "疑似温和"} for tok in tokens)
    return has_halo, is_turbid


def _parse_condition_dict(raw_val: Optional[str]) -> Dict[str, Any]:
    if not raw_val or not isinstance(raw_val, str) or not raw_val.strip():
        return {}
    try:
        parsed = json.loads(raw_val)
        return dict(parsed) if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _merge_assay_condition_json(
    existing_raw: Optional[str],
    patch: Optional[Mapping[str, Any]],
) -> Optional[str]:
    """合并在线表格独立列解析出的表型标记与读板时点；patch 为 None 时原样保留旧值。"""
    if patch is None:
        return existing_raw
    cond = _parse_condition_dict(existing_raw)
    if "has_halo" in patch:
        if bool(patch["has_halo"]):
            cond["has_halo"] = True
        else:
            cond.pop("has_halo", None)
    if "is_turbid" in patch:
        if bool(patch["is_turbid"]):
            cond["is_turbid"] = True
        else:
            cond.pop("is_turbid", None)
    if "read_timepoint" in patch:
        tp = str(patch["read_timepoint"] or "").strip()
        if tp:
            cond["read_timepoint"] = tp
        else:
            cond.pop("read_timepoint", None)
    if not cond:
        return None
    return json.dumps(cond, ensure_ascii=False)


def _parse_assay_cell(raw_val: Any, metric_mode: str = "auto") -> Optional[Dict[str, Any]]:
    text = "" if raw_val is None else str(raw_val).strip()
    if not text or text.upper() in {"NA", "N/A", "NULL", "NONE"}:
        return None

    upper = text.upper()
    if upper in _SPOT_GRADE_SCORES:
        canonical = "CL" if upper == "CL" else text
        return {"spot_grade": canonical, "lysis_score": _SPOT_GRADE_SCORES[upper], "eop": None}

    try:
        num = float(text)
    except ValueError:
        return {"spot_grade": text, "lysis_score": 0, "eop": None}

    if metric_mode == "eop" or ("." in text and not text.endswith(".0")) or num > 5.0 or (0.0 < num < 1.0):
        score = 5 if num >= 1.0 else (4 if num >= 0.5 else (3 if num >= 0.1 else (2 if num >= 0.01 else (1 if num > 0 else 0))))
        return {"spot_grade": None, "lysis_score": score, "eop": num}

    int_score = max(0, min(5, int(round(num))))
    return {"spot_grade": None, "lysis_score": int_score, "eop": None}


def _supports_kwarg(fn: Any, kwarg_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kwarg_name:
            return True
    return False


def _normalize_assay_date_key(raw_date: Any) -> str:
    """将测定日期归一化为 YYYY-MM-DD 键；无法解析但非空时保留去空白原文。"""
    from .matching_analytics import normalize_assay_date

    return normalize_assay_date(raw_date) or ""


def _assign_dated_external_row_keys(normalized: List[Dict[str, Any]]) -> None:
    """为同一 (scope, phage, host, rep) 的多日期或同日多条测定分配稳定唯一键。

    兼容策略：
    - 仅出现 1 次的组合保持原基础键（零冗余更新存量单日期老记录）；
    - 出现多次时按 (标准化日期, 原行序) 排序：最早一条沿用基础兼容键，
      后续不同日期附加 `::date=YYYY-MM-DD`，同日多条依次追加 `#2`/`#3`。
    """
    groups: Dict[str, List[int]] = {}
    for idx, row in enumerate(normalized):
        raw_key = str(row.get("external_row_key") or "").strip()
        if not raw_key:
            continue
        base_key = raw_key.split("::date=", 1)[0].split("::row=", 1)[0]
        groups.setdefault(base_key, []).append(idx)

    for base_key, indices in groups.items():
        if len(indices) <= 1:
            normalized[indices[0]]["external_row_key"] = base_key
            continue

        ordered = sorted(
            indices,
            key=lambda i: (
                _normalize_assay_date_key(normalized[i].get("assay_date")) or "9999-99-99",
                i,
            ),
        )
        used_keys: set[str] = set()
        date_counts: Dict[str, int] = {}
        for pos, row_idx in enumerate(ordered):
            norm_date = _normalize_assay_date_key(normalized[row_idx].get("assay_date"))
            seq_in_date = date_counts.get(norm_date, 0) + 1
            date_counts[norm_date] = seq_in_date

            if pos == 0:
                candidate = base_key
            elif norm_date:
                candidate = (
                    f"{base_key}::date={norm_date}"
                    if seq_in_date == 1
                    else f"{base_key}::date={norm_date}#{seq_in_date}"
                )
            else:
                candidate = f"{base_key}::row={pos + 1}"

            while candidate in used_keys:
                seq_in_date += 1
                candidate = (
                    f"{base_key}::date={norm_date}#{seq_in_date}"
                    if norm_date
                    else f"{base_key}::row={pos + 1}#{seq_in_date}"
                )
            used_keys.add(candidate)
            normalized[row_idx]["external_row_key"] = candidate


def _normalize_assay_long_rows(
    dataset: TabularDataset,
    mapping: Optional[Dict[str, Any]],
    connector_id: str,
    panel_id: Optional[str],
) -> List[Dict[str, Any]]:
    col_idx = _build_col_index(dataset.headers, mapping, _ASSAY_LONG_ALIASES)
    scope = panel_id or connector_id
    normalized: List[Dict[str, Any]] = []
    for raw_row in dataset.rows:
        phage_code = _cell(raw_row, col_idx.get("phage_code"))
        phage_name = _cell(raw_row, col_idx.get("phage_name"))
        host_code = _cell(raw_row, col_idx.get("host_code"))
        host_name = _cell(raw_row, col_idx.get("host_name"))
        if any(tok.startswith("示例") for tok in (phage_code, phage_name, host_code, host_name) if tok):
            continue
        effective_phage_name = phage_name or phage_code
        effective_host_name = host_name or host_code
        if not effective_phage_name or not effective_host_name:
            continue

        spot_grade = _cell(raw_row, col_idx.get("spot_grade")) or None
        lysis_score = _to_int_or_none(_cell(raw_row, col_idx.get("lysis_score")))
        eop = _to_float_or_none(_cell(raw_row, col_idx.get("eop")))

        if lysis_score is None and spot_grade:
            parsed = _parse_assay_cell(spot_grade)
            if parsed is not None:
                lysis_score = parsed["lysis_score"]
                if eop is None:
                    eop = parsed["eop"]

        rep_raw = _to_int_or_none(_cell(raw_row, col_idx.get("replicate_index")))
        rep_idx = max(1, rep_raw) if rep_raw is not None else 1
        ext_phage = phage_code or effective_phage_name
        ext_host = host_code or effective_host_name
        ext_key = (
            f"{scope}::{ext_phage}::{ext_host}"
            if rep_idx == 1
            else f"{scope}::{ext_phage}::{ext_host}::{rep_idx}"
        )

        effective_score = lysis_score if lysis_score is not None else 0
        condition_patch: Optional[Dict[str, Any]] = None
        has_flags_col = "phenotype_flags" in col_idx
        has_tp_col = "read_timepoint" in col_idx
        if has_flags_col or has_tp_col:
            condition_patch = {}
            if has_flags_col:
                has_halo, is_turbid = _parse_phenotype_flags(
                    _cell(raw_row, col_idx.get("phenotype_flags"))
                )
                if spot_grade == "-" and effective_score <= 0:
                    has_halo = False
                    is_turbid = False
                condition_patch["has_halo"] = has_halo
                condition_patch["is_turbid"] = is_turbid
            if has_tp_col:
                condition_patch["read_timepoint"] = (
                    _cell(raw_row, col_idx.get("read_timepoint")) or None
                )

        normalized.append(
            {
                "phage_code": phage_code or None,
                "phage_name": effective_phage_name,
                "host_code": host_code or None,
                "host_name": effective_host_name,
                "host_species": _cell(raw_row, col_idx.get("host_species")) or None,
                "assay_type": _cell(raw_row, col_idx.get("assay_type")) or "spot",
                "spot_grade": spot_grade,
                "lysis_score": effective_score,
                "eop": eop,
                "plaque_diameter_mm": _to_float_or_none(_cell(raw_row, col_idx.get("plaque_diameter_mm"))),
                "halo_diameter_mm": _to_float_or_none(_cell(raw_row, col_idx.get("halo_diameter_mm"))),
                "moi": _to_float_or_none(_cell(raw_row, col_idx.get("moi"))),
                "replicate_index": rep_idx,
                "assay_date": _cell(raw_row, col_idx.get("assay_date")) or None,
                "operator": _cell(raw_row, col_idx.get("operator")) or None,
                "notes": _cell(raw_row, col_idx.get("notes")) or None,
                "panel_name": _cell(raw_row, col_idx.get("panel_name")) or None,
                "condition_patch": condition_patch,
                "external_row_key": ext_key,
            }
        )
    _assign_dated_external_row_keys(normalized)
    return normalized


_SYNTHETIC_EMPTY_HEADER_RE = re.compile(r"^Col_\d+$")


def _extract_single_matrix_rows(
    title: str,
    headers: Sequence[Any],
    rows: Sequence[Sequence[Any]],
    *,
    mapping: Optional[Dict[str, Any]],
    connector_id: str,
    panel_id: Optional[str],
) -> Tuple[List[Dict[str, Any]], int]:
    """将单张二维矩阵工作表展开为标准化配型测定行（自动跳过空白未测格与示例占位行列）。"""
    clean_headers = ["" if h is None else str(h).strip() for h in headers]
    if len(clean_headers) < 2:
        return [], 0

    user_map = mapping or {}
    phage_col_spec = user_map.get("phage_col")
    phage_col_idx = 0
    if isinstance(phage_col_spec, int) and 0 <= phage_col_spec < len(clean_headers):
        phage_col_idx = phage_col_spec
    elif isinstance(phage_col_spec, str) and phage_col_spec.strip():
        lower_map = {h.lower(): i for i, h in enumerate(clean_headers)}
        phage_col_idx = lower_map.get(phage_col_spec.strip().lower(), 0)

    selected_hosts = user_map.get("host_cols")
    allowed_set = (
        {str(h).strip() for h in selected_hosts if str(h).strip()}
        if isinstance(selected_hosts, list) and selected_hosts
        else None
    )
    host_col_indices: List[int] = []
    for idx, header in enumerate(clean_headers):
        if (
            idx == phage_col_idx
            or not header
            or header.startswith("示例")
            or _SYNTHETIC_EMPTY_HEADER_RE.match(header)
        ):
            continue
        if allowed_set is not None and header not in allowed_set:
            continue
        host_col_indices.append(idx)

    metric_mode = str(user_map.get("metric_mode") or "auto")
    assay_type = str(user_map.get("assay_type") or "spot")
    scope = panel_id or connector_id
    out: List[Dict[str, Any]] = []
    skipped_unparsed = 0

    for raw_row in rows:
        row_list = list(raw_row)
        phage_name = _cell(row_list, phage_col_idx)
        if not phage_name or phage_name.startswith("示例"):
            continue
        for c_idx in host_col_indices:
            host_name = clean_headers[c_idx]
            raw_val = row_list[c_idx] if c_idx < len(row_list) else None
            text_val = "" if raw_val is None else str(raw_val).strip()
            if not text_val:
                continue
            parsed = parse_compact_grade(text_val)
            if parsed is None:
                if metric_mode == "eop":
                    parsed = _parse_assay_cell(text_val, metric_mode="eop")
                else:
                    skipped_unparsed += 1
                    continue
            if parsed is None:
                continue
            out.append(
                {
                    "phage_code": phage_name,
                    "phage_name": phage_name,
                    "host_code": host_name,
                    "host_name": host_name,
                    "host_species": None,
                    "assay_type": assay_type,
                    "spot_grade": parsed["spot_grade"],
                    "lysis_score": parsed["lysis_score"],
                    "eop": parsed["eop"],
                    "plaque_diameter_mm": None,
                    "halo_diameter_mm": None,
                    "moi": None,
                    "replicate_index": 1,
                    "assay_date": None,
                    "operator": None,
                    "notes": None,
                    "condition_patch": {
                        "has_halo": bool(parsed.get("has_halo")),
                        "is_turbid": bool(parsed.get("is_turbid")),
                    },
                    "external_row_key": f"{scope}::{phage_name}::{host_name}",
                    "source_sheet": title,
                    "_from_matrix": True,
                }
            )
    return out, skipped_unparsed


def _normalize_matching_matrix_datasets(
    sheets_info: Sequence[Mapping[str, Any]],
    mapping: Optional[Dict[str, Any]],
    connector_id: str,
    panel_id: Optional[str],
) -> Tuple[List[Dict[str, Any]], Dict[str, int], int]:
    """合并多张分属配型矩阵表为去重后的测定列表，返回 (normalized_rows, sheet_counts, skipped_unparsed)。"""
    dedup_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    sheet_counts: Dict[str, int] = {}
    total_unparsed = 0
    for sh in sheets_info:
        title = str(sh.get("title") or "配型矩阵").strip() or "配型矩阵"
        headers = sh.get("headers") or []
        rows = sh.get("rows") or []
        part, unparsed = _extract_single_matrix_rows(
            title,
            headers,
            rows,
            mapping=mapping,
            connector_id=connector_id,
            panel_id=panel_id,
        )
        total_unparsed += unparsed
        sheet_counts[title] = len(part)
        for item in part:
            pair_key = (str(item["phage_name"]).strip().lower(), str(item["host_name"]).strip().lower())
            dedup_map[pair_key] = item
    return list(dedup_map.values()), sheet_counts, total_unparsed


def _normalize_assay_wide_matrix(
    dataset: TabularDataset,
    mapping: Optional[Dict[str, Any]],
    connector_id: str,
    panel_id: Optional[str],
) -> List[Dict[str, Any]]:
    rows, _counts, _skipped = _normalize_matching_matrix_datasets(
        [{"title": dataset.source_label or "配型矩阵", "headers": dataset.headers, "rows": dataset.rows}],
        mapping,
        connector_id,
        panel_id,
    )
    return rows


class BiobankSyncPipeline:
    """连接器配置管理、ETL 预览比对、快照归档与事务写入引擎。"""

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        secret_store: Optional[BiobankSecretStore] = None,
        plugin_manager: Optional[ConnectorPluginManager] = None,
        snapshots_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        from ...db_paths import resolve_default_db_path, resolve_storage_subdir

        self.db_path = Path(db_path) if db_path is not None else resolve_default_db_path()
        self.secret_store = secret_store or BiobankSecretStore()
        self.plugin_manager = plugin_manager or ConnectorPluginManager(db_path=self.db_path)
        self.snapshots_dir = (
            Path(snapshots_dir) if snapshots_dir is not None else resolve_storage_subdir("biobank", "snapshots")
        )
        self._db_ready = False

    def _connect(self) -> sqlite3.Connection:
        if not self._db_ready:
            StrainDBManager(self.db_path).cleanup()
            self._db_ready = True
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        ensure_biobank_schema(conn.cursor())
        conn.commit()
        return conn

    def _secret_keys_for_plugin(self, plugin_id: str) -> set[str]:
        keys = set(_FALLBACK_SECRET_KEYS)
        for item in self.plugin_manager.list_plugins():
            if item["plugin_id"] == plugin_id:
                for fld in item["manifest"].get("config_schema") or []:
                    if fld.get("field_type") == "password" and fld.get("key"):
                        keys.add(str(fld["key"]))
                break
        return keys

    def _split_config_and_secrets(
        self,
        plugin_id: str,
        raw_config: Optional[Dict[str, Any]],
        explicit_secrets: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        secret_keys = self._secret_keys_for_plugin(plugin_id)
        clean_config: Dict[str, Any] = {}
        extracted_secrets: Dict[str, Any] = {}

        for key, val in (raw_config or {}).items():
            if key in secret_keys:
                extracted_secrets[key] = val
            else:
                clean_config[key] = val

        for key, val in (explicit_secrets or {}).items():
            extracted_secrets[key] = val

        return clean_config, extracted_secrets

    def _row_to_connector(self, row: sqlite3.Row) -> Dict[str, Any]:
        cid = str(row["id"])
        config_raw = row["config_json"]
        mapping_raw = row["mapping_profile_json"]
        config = json.loads(config_raw) if config_raw else {}
        mapping_profile = json.loads(mapping_raw) if mapping_raw else {}
        keys = set(row.keys())
        return {
            "id": cid,
            "plugin_id": row["plugin_id"],
            "name": row["name"],
            "enabled": bool(row["enabled"]),
            "config": config,
            "masked_secrets": self.secret_store.get_masked_secrets(cid),
            "mapping_profile": mapping_profile,
            "target_type": row["target_type"] or "matching_assays",
            "last_sync_status": row["last_sync_status"],
            "last_sync_at": row["last_sync_at"],
            "last_error": row["last_error"],
            "auto_sync_enabled": bool(row["auto_sync_enabled"]) if "auto_sync_enabled" in keys else False,
            "sync_interval_minutes": int(row["sync_interval_minutes"] or 30) if "sync_interval_minutes" in keys else 30,
            "auto_sync_sheet_id": row["auto_sync_sheet_id"] if "auto_sync_sheet_id" in keys else None,
            "last_checked_at": row["last_checked_at"] if "last_checked_at" in keys else None,
            "last_fingerprint": row["last_fingerprint"] if "last_fingerprint" in keys else None,
            "last_change_status": (row["last_change_status"] or "never") if "last_change_status" in keys else "never",
            "last_changed_at": row["last_changed_at"] if "last_changed_at" in keys else None,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_connectors(self) -> List[Dict[str, Any]]:
        """列出所有连接器配置（仅含脱敏后的密钥掩码）。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM biobank_connectors ORDER BY updated_at DESC, created_at DESC"
            ).fetchall()
            return [self._row_to_connector(r) for r in rows]
        finally:
            conn.close()

    def get_connector(self, connector_id: str) -> Dict[str, Any]:
        """查询单个连接器详情（仅含脱敏掩码）。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM biobank_connectors WHERE id = ?",
                (connector_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"连接器不存在: {connector_id}")
            return self._row_to_connector(row)
        finally:
            conn.close()

    def create_connector(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """创建连接器配置并隔离存储敏感密钥。"""
        plugin_id = str(payload.get("plugin_id") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not plugin_id or not name:
            raise ValueError("创建连接器必须提供 plugin_id 与 name")

        # 确认插件存在
        known_ids = {item["plugin_id"] for item in self.plugin_manager.list_plugins()}
        if plugin_id not in known_ids:
            raise KeyError(f"未知的插件 ID: {plugin_id}")

        connector_id = str(payload.get("id") or "").strip() or f"conn_{uuid.uuid4().hex[:12]}"
        clean_config, extracted_secrets = self._split_config_and_secrets(
            plugin_id,
            payload.get("config"),
            payload.get("secrets"),
        )
        if extracted_secrets:
            self.secret_store.set_secrets(connector_id, extracted_secrets, merge=False)

        now = datetime.now().isoformat()
        target_type = str(payload.get("target_type") or "matching_assays")
        mapping_profile = payload.get("mapping_profile") or {}
        enabled = 1 if payload.get("enabled", True) else 0

        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO biobank_connectors (
                    id, plugin_id, name, enabled, config_json, mapping_profile_json,
                    target_type, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    connector_id,
                    plugin_id,
                    name,
                    enabled,
                    json.dumps(clean_config, ensure_ascii=False),
                    json.dumps(mapping_profile, ensure_ascii=False),
                    target_type,
                    now,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_connector(connector_id)

    def update_connector(self, connector_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """更新连接器配置；传入的敏感字段自动剥离并合并写入 SecretStore。"""
        existing = self.get_connector(connector_id)
        plugin_id = str(payload.get("plugin_id") or existing["plugin_id"]).strip()
        name = str(payload.get("name") or existing["name"]).strip()
        target_type = str(payload.get("target_type") or existing["target_type"])
        enabled = 1 if payload.get("enabled", existing["enabled"]) else 0

        raw_cfg = payload["config"] if "config" in payload else existing["config"]
        clean_config, extracted_secrets = self._split_config_and_secrets(
            plugin_id,
            raw_cfg,
            payload.get("secrets"),
        )
        if extracted_secrets:
            self.secret_store.set_secrets(connector_id, extracted_secrets, merge=True)

        mapping_profile = (
            payload["mapping_profile"] if "mapping_profile" in payload else existing["mapping_profile"]
        )
        now = datetime.now().isoformat()
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE biobank_connectors
                SET plugin_id = ?, name = ?, enabled = ?, config_json = ?,
                    mapping_profile_json = ?, target_type = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    plugin_id,
                    name,
                    enabled,
                    json.dumps(clean_config, ensure_ascii=False),
                    json.dumps(mapping_profile, ensure_ascii=False),
                    target_type,
                    now,
                    connector_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_connector(connector_id)

    def delete_connector(self, connector_id: str) -> bool:
        """删除连接器并同步销毁隔离密钥。"""
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM biobank_connectors WHERE id = ?", (connector_id,))
            conn.commit()
            deleted = cur.rowcount > 0
        finally:
            conn.close()
        self.secret_store.delete_secrets(connector_id)
        return deleted

    def _get_runtime_context(self, connector_id: str) -> Tuple[Dict[str, Any], Any, Dict[str, str]]:
        record = self.get_connector(connector_id)
        instance = self.plugin_manager.get_connector_instance(record["plugin_id"])
        secrets = self.secret_store.get_secrets(connector_id)
        return record, instance, secrets

    def test_connector(self, connector_id: str) -> Dict[str, Any]:
        record, instance, secrets = self._get_runtime_context(connector_id)
        res = instance.test_connection(record["config"], secrets)
        return res.model_dump()

    def build_oauth_url(self, connector_id: str, state: Optional[str] = None) -> str:
        record, instance, _ = self._get_runtime_context(connector_id)
        return instance.build_auth_url(record["config"], state=state)

    def exchange_oauth_code(self, connector_id: str, code: str) -> Dict[str, Any]:
        record, instance, secrets = self._get_runtime_context(connector_id)
        token_dict = instance.exchange_oauth_code(record["config"], secrets, code)
        self.secret_store.set_secrets(connector_id, token_dict, merge=True)
        return {
            "ok": True,
            "connector_id": connector_id,
            "masked_secrets": self.secret_store.get_masked_secrets(connector_id),
        }

    def list_connector_sheets(self, connector_id: str, *, force_refresh: bool = False) -> List[Dict[str, Any]]:
        record, instance, secrets = self._get_runtime_context(connector_id)
        if force_refresh and _supports_kwarg(instance.list_sheets, "force_refresh"):
            sheets = instance.list_sheets(record["config"], secrets, force_refresh=True)
        else:
            sheets = instance.list_sheets(record["config"], secrets)
        return [s.model_dump() for s in sheets]

    def update_auto_sync_config(
        self,
        connector_id: str,
        *,
        auto_sync_enabled: bool,
        sync_interval_minutes: int = 30,
        auto_sync_sheet_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """更新连接器定期查询与自动同步策略配置。"""
        self.get_connector(connector_id)
        interval = max(5, min(1440, int(sync_interval_minutes)))
        now = datetime.now().isoformat()
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE biobank_connectors
                SET auto_sync_enabled = ?, sync_interval_minutes = ?,
                    auto_sync_sheet_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (1 if auto_sync_enabled else 0, interval, auto_sync_sheet_id, now, connector_id),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_connector(connector_id)

    def update_connector_check_state(
        self,
        connector_id: str,
        *,
        last_change_status: str,
        last_checked_at: Optional[str] = None,
        last_fingerprint: Optional[str] = None,
        last_changed_at: Optional[str] = None,
        last_error: Optional[str] = None,
        clear_error: bool = False,
    ) -> None:
        """原子更新连接器远端变更检测状态与内容指纹。"""
        now = datetime.now().isoformat()
        conn = self._connect()
        try:
            sets = ["last_change_status = ?", "updated_at = ?"]
            params: List[Any] = [last_change_status, now]
            if last_checked_at is not None:
                sets.append("last_checked_at = ?")
                params.append(last_checked_at)
            if last_fingerprint is not None:
                sets.append("last_fingerprint = ?")
                params.append(last_fingerprint)
            if last_changed_at is not None:
                sets.append("last_changed_at = ?")
                params.append(last_changed_at)
            if clear_error:
                sets.append("last_error = NULL")
            elif last_error is not None:
                sets.append("last_error = ?")
                params.append(last_error)
            params.append(connector_id)
            conn.execute(
                f"UPDATE biobank_connectors SET {', '.join(sets)} WHERE id = ?",
                tuple(params),
            )
            conn.commit()
        finally:
            conn.close()

    def get_target_record_count(self, target_type: str) -> int:
        """统计目标本地数据表当前总行数，用于判定是否需触发首次建库。"""
        table = "records" if target_type == "strain_records" else "phage_host_assays"
        conn = self._connect()
        try:
            row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
            return int(row["cnt"]) if row else 0
        finally:
            conn.close()

    def _load_genus_name_map(self) -> Dict[str, str]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT genus_code, genus_cn FROM biobank_genus_rules").fetchall()
            return {
                str(r["genus_code"]).strip().upper(): str(r["genus_cn"]).strip()
                for r in rows
                if r["genus_code"] and r["genus_cn"]
            }
        finally:
            conn.close()

    def _fetch_and_normalize_detailed(
        self,
        connector_id: str,
        *,
        sheet_id: Optional[str],
        target_type: Optional[str],
        layout_mode: str,
        mapping: Optional[Dict[str, Any]],
        panel_id: Optional[str],
        raw_text: Optional[str],
        force_refresh: bool = False,
    ) -> Tuple[Dict[str, Any], TabularDataset, str, List[Dict[str, Any]], Dict[str, Any]]:
        record, instance, secrets = self._get_runtime_context(connector_id)
        resolved_target = target_type or record["target_type"] or "matching_assays"
        merged_mapping = dict(record.get("mapping_profile") or {})
        if mapping:
            merged_mapping.update(mapping)

        kwargs: Dict[str, Any] = {}
        if raw_text is not None:
            kwargs["raw_text"] = raw_text
        if force_refresh and _supports_kwarg(instance.fetch_sheet, "force_refresh"):
            kwargs["force_refresh"] = True
        dataset = instance.fetch_sheet(record["config"], secrets, sheet_id=sheet_id, **kwargs)

        clean_stats: Dict[str, Any] = {
            "skipped_example_rows": 0,
            "skipped_placeholder_rows": 0,
            "skipped_blank_rows": 0,
            "warnings": [],
            "warning_count": 0,
            "sheet_counts": {},
        }
        if resolved_target == "strain_records":
            genus_name_map = self._load_genus_name_map()
            normalized, clean_stats = normalize_strain_rows_detailed(
                dataset,
                merged_mapping,
                genus_name_map=genus_name_map,
            )
        elif (
            isinstance(dataset.raw_payload, dict)
            and dataset.raw_payload.get("matching_pull_kind") == "matrix_workbook"
        ):
            matrix_sheets = dataset.raw_payload.get("sheets") or []
            normalized, sheet_counts, skipped_unparsed = _normalize_matching_matrix_datasets(
                matrix_sheets,
                merged_mapping,
                connector_id,
                panel_id,
            )
            clean_stats["layout_detected"] = "matrix_workbook"
            clean_stats["sheet_counts"] = sheet_counts
            clean_stats["skipped_blank_rows"] = skipped_unparsed
        elif layout_mode == "wide_matrix" or is_matching_matrix_grid(
            dataset.source_label or "", dataset.headers
        ):
            normalized, sheet_counts, skipped_unparsed = _normalize_matching_matrix_datasets(
                [
                    {
                        "title": dataset.source_label or "配型矩阵",
                        "headers": dataset.headers,
                        "rows": dataset.rows,
                    }
                ],
                merged_mapping,
                connector_id,
                panel_id,
            )
            clean_stats["layout_detected"] = "matrix_workbook"
            clean_stats["sheet_counts"] = sheet_counts
            clean_stats["skipped_blank_rows"] = skipped_unparsed
        else:
            clean_stats["layout_detected"] = "long_table"
            normalized = _normalize_assay_long_rows(dataset, merged_mapping, connector_id, panel_id)
            if SOURCE_SHEET_COLUMN in dataset.headers:
                sheet_idx = dataset.headers.index(SOURCE_SHEET_COLUMN)
                sheet_counts: Dict[str, int] = {}
                col_idx = _build_col_index(dataset.headers, merged_mapping, _ASSAY_LONG_ALIASES)
                for raw_row in dataset.rows:
                    p_tok = _cell(raw_row, col_idx.get("phage_name")) or _cell(raw_row, col_idx.get("phage_code"))
                    h_tok = _cell(raw_row, col_idx.get("host_name")) or _cell(raw_row, col_idx.get("host_code"))
                    if p_tok.startswith("示例") or h_tok.startswith("示例") or not p_tok or not h_tok:
                        continue
                    src_sheet = _cell(raw_row, sheet_idx)
                    if src_sheet:
                        sheet_counts[src_sheet] = sheet_counts.get(src_sheet, 0) + 1
                clean_stats["sheet_counts"] = sheet_counts

        return record, dataset, resolved_target, normalized, clean_stats

    def _classify_strain_diff_detailed(
        self,
        conn: sqlite3.Connection,
        rows: List[Dict[str, Any]],
    ) -> Tuple[
        List[Tuple[str, Optional[str], Dict[str, Any]]],
        Dict[str, int],
        set[str],
        Dict[str, Any],
    ]:
        existing_by_code: Dict[str, sqlite3.Row] = {}
        existing_by_name_sp: Dict[Tuple[str, str], sqlite3.Row] = {}
        existing_meta_by_id: Dict[str, Any] = {}
        for rec in conn.execute(
            """
            SELECT id, name, accession, species, strain, sample_type, sequence_type, sequence,
                   source, host, collection_date, country, freezer_id, box_id, position, sample_code,
                   code_source, code_category, code_genus, code_serial, metadata
            FROM records
            """
        ).fetchall():
            rid = str(rec["id"])
            existing_meta_by_id[rid] = rec["metadata"]
            if rec["sample_code"]:
                existing_by_code[str(rec["sample_code"]).strip().upper()] = rec
            key = (str(rec["name"] or "").strip(), str(rec["species"] or "").strip())
            if key[0]:
                existing_by_name_sp[key] = rec

        items: List[Tuple[str, Optional[str], Dict[str, Any]]] = []
        changed_ids: set[str] = set()
        counts: Dict[str, int] = {
            "new": 0,
            "update": 0,
            "conflict": 0,
            "skip": 0,
            "unchanged": 0,
            "field_changed": 0,
        }
        for row in rows:
            code = str(row.get("sample_code") or "").strip().upper()
            name_sp = (str(row.get("name") or "").strip(), str(row.get("species") or "").strip())
            matched_row = existing_by_code.get(code) if code else None
            if matched_row is None and name_sp[0]:
                matched_row = existing_by_name_sp.get(name_sp)
            if matched_row is not None:
                matched_id = str(matched_row["id"])
                counts["conflict"] += 1
                if is_strain_record_changed(matched_row, row):
                    changed_ids.add(matched_id)
                    counts["field_changed"] += 1
                else:
                    counts["unchanged"] += 1
                items.append(("conflict", matched_id, row))
            else:
                counts["new"] += 1
                items.append(("new", None, row))
        return items, counts, changed_ids, existing_meta_by_id

    @staticmethod
    def _is_assay_row_changed(
        existing: sqlite3.Row,
        incoming: Dict[str, Any],
        *,
        resolved_species: Optional[str] = None,
        resolved_phage_id: Optional[str] = None,
        resolved_host_id: Optional[str] = None,
    ) -> bool:
        for field in ("phage_name", "host_name", "assay_type", "spot_grade", "assay_date", "operator", "notes"):
            old_v = str(existing[field] or "").strip()
            new_v = str(incoming.get(field) or "").strip()
            if old_v != new_v:
                return True
        old_species = str(existing["host_species"] or "").strip()
        new_species = str(incoming.get("host_species") or resolved_species or "").strip()
        if old_species != new_species:
            return True
        if resolved_phage_id and str(existing["phage_sample_id"] or "").strip() != resolved_phage_id:
            return True
        if resolved_host_id and not str(existing["host_strain_id"] or "").strip():
            return True
        if int(existing["lysis_score"] or 0) != int(incoming.get("lysis_score") or 0):
            return True
        if int(existing["replicate_index"] or 1) != int(incoming.get("replicate_index") or 1):
            return True
        for num_field in ("eop", "plaque_diameter_mm", "halo_diameter_mm", "moi"):
            old_n = existing[num_field]
            new_n = incoming.get(num_field)
            if (old_n is None) != (new_n is None):
                return True
            if old_n is not None and new_n is not None and abs(float(old_n) - float(new_n)) > 1e-9:
                return True
        if incoming.get("condition_patch") is not None:
            old_cond = _parse_condition_dict(existing["condition_json"])
            merged_raw = _merge_assay_condition_json(
                existing["condition_json"], incoming.get("condition_patch")
            )
            new_cond = _parse_condition_dict(merged_raw)
            if old_cond != new_cond:
                return True
        incoming_ext = str(incoming.get("external_row_key") or "").strip()
        existing_ext = str(existing["external_row_key"] or "").strip()
        if ("::date=" in incoming_ext or "::row=" in incoming_ext) and incoming_ext != existing_ext:
            return True
        return False

    def _classify_assay_diff(
        self,
        conn: sqlite3.Connection,
        rows: List[Dict[str, Any]],
        panel_id: Optional[str],
    ) -> Tuple[List[Tuple[str, Optional[str], Dict[str, Any]]], Dict[str, int]]:
        items, counts, _changed_ids = self._classify_assay_diff_detailed(conn, rows, panel_id)
        return items, counts

    @staticmethod
    def _build_assay_match_indexes(conn: sqlite3.Connection) -> Dict[str, Any]:
        """构建有效测定记录的 external_row_key / 面板 / 全局（含按日期细分）匹配索引。"""
        by_ext: Dict[str, List[sqlite3.Row]] = {}
        by_panel_ids: Dict[Tuple[str, str, str, int], sqlite3.Row] = {}
        by_panel_names: Dict[Tuple[str, str, str, int], sqlite3.Row] = {}
        by_ids_global: Dict[Tuple[str, str, int], sqlite3.Row] = {}
        by_panel_ids_dated: Dict[Tuple[str, str, str, int, str], List[sqlite3.Row]] = {}
        by_panel_names_dated: Dict[Tuple[str, str, str, int, str], List[sqlite3.Row]] = {}
        by_ids_global_dated: Dict[Tuple[str, str, int, str], List[sqlite3.Row]] = {}
        by_pair_ids: Dict[Tuple[str, str], List[sqlite3.Row]] = {}
        by_pair_names: Dict[Tuple[str, str], List[sqlite3.Row]] = {}
        ambig_panel_ids: set[Tuple[str, str, str, int]] = set()
        ambig_panel_names: set[Tuple[str, str, str, int]] = set()
        ambig_ids_global: set[Tuple[str, str, int]] = set()

        active_assays = conn.execute(
            """
            SELECT a.* FROM phage_host_assays a
            WHERE a.plate_id IS NULL OR (
                a.plate_id NOT IN (SELECT id FROM matching_plates WHERE status = 'void')
                AND NOT EXISTS (
                    SELECT 1 FROM matching_plate_wells w
                    WHERE w.plate_id = a.plate_id AND w.well_label = a.well_label AND w.well_status = 'void'
                )
            )
            """
        ).fetchall()
        for rec in active_assays:
            if rec["external_row_key"]:
                by_ext.setdefault(str(rec["external_row_key"]), []).append(rec)
            rec_panel = str(rec["panel_id"] or "")
            rep = int(rec["replicate_index"] or 1)
            rec_date = _normalize_assay_date_key(rec["assay_date"])
            pid_raw = str(rec["phage_sample_id"] or "").strip().lower()
            hid_raw = str(rec["host_strain_id"] or "").strip().lower()
            p_name = str(rec["phage_name"] or "").strip().lower() or pid_raw
            h_name = str(rec["host_name"] or "").strip().lower()
            if pid_raw and hid_raw:
                by_pair_ids.setdefault((pid_raw, hid_raw), []).append(rec)
                global_key = (pid_raw, hid_raw, rep)
                if global_key in by_ids_global:
                    ambig_ids_global.add(global_key)
                else:
                    by_ids_global[global_key] = rec
                if rec_date:
                    by_ids_global_dated.setdefault((pid_raw, hid_raw, rep, rec_date), []).append(rec)
            if p_name and h_name:
                by_pair_names.setdefault((p_name, h_name), []).append(rec)
            for idx_map, ambig_set, dated_map, pk, hk in (
                (by_panel_ids, ambig_panel_ids, by_panel_ids_dated, pid_raw, hid_raw),
                (by_panel_names, ambig_panel_names, by_panel_names_dated, p_name, h_name),
            ):
                if not pk or not hk:
                    continue
                pair_key = (rec_panel, pk, hk, rep)
                if pair_key in idx_map:
                    ambig_set.add(pair_key)
                else:
                    idx_map[pair_key] = rec
                if rec_date:
                    dated_map.setdefault((rec_panel, pk, hk, rep, rec_date), []).append(rec)

        return {
            "by_ext": by_ext,
            "by_panel_ids": by_panel_ids,
            "by_panel_names": by_panel_names,
            "by_ids_global": by_ids_global,
            "by_panel_ids_dated": by_panel_ids_dated,
            "by_panel_names_dated": by_panel_names_dated,
            "by_ids_global_dated": by_ids_global_dated,
            "by_pair_ids": by_pair_ids,
            "by_pair_names": by_pair_names,
            "ambig_panel_ids": ambig_panel_ids,
            "ambig_panel_names": ambig_panel_names,
            "ambig_ids_global": ambig_ids_global,
        }

    @staticmethod
    def _resolve_matrix_consensus_target(
        row: Dict[str, Any],
        *,
        indexes: Dict[str, Any],
        claimed_local_ids: set[str],
        resolved_pid: str,
        resolved_hid: str,
        row_panel: str,
    ) -> Tuple[Optional[sqlite3.Row], Optional[Dict[str, Any]]]:
        """矩阵拉取定位本地配对共识主记录（优先限面板，其次全局 id / 名称桶）。"""
        pid_low = resolved_pid.lower()
        hid_low = resolved_hid.lower()
        p_name = str(row.get("phage_name") or "").strip().lower()
        h_name = str(row.get("host_name") or "").strip().lower()

        candidates: List[sqlite3.Row] = []
        seen_candidate_ids: set[str] = set()
        if pid_low and hid_low:
            for rec in indexes["by_pair_ids"].get((pid_low, hid_low), ()):
                rid = str(rec["id"])
                if rid not in seen_candidate_ids:
                    seen_candidate_ids.add(rid)
                    candidates.append(rec)
        if p_name and h_name:
            for rec in indexes["by_pair_names"].get((p_name, h_name), ()):
                rid = str(rec["id"])
                if rid in seen_candidate_ids:
                    continue
                rec_pid = str(rec["phage_sample_id"] or "").strip().lower()
                rec_hid = str(rec["host_strain_id"] or "").strip().lower()
                pid_compat = not pid_low or not rec_pid or rec_pid.startswith("ext:") or rec_pid == pid_low
                hid_compat = not hid_low or not rec_hid or rec_hid == hid_low
                if pid_compat and hid_compat:
                    seen_candidate_ids.add(rid)
                    candidates.append(rec)
        if not candidates:
            ext_key = str(row.get("external_row_key") or "")
            candidates = list(indexes["by_ext"].get(ext_key, ()))
        if row_panel:
            panel_filtered = [c for c in candidates if str(c["panel_id"] or "") == row_panel]
            if panel_filtered:
                candidates = panel_filtered
        unclaimed = [c for c in candidates if str(c["id"]) not in claimed_local_ids]
        if not unclaimed:
            return None, None
        consensus = resolve_pair_consensus([dict(c) for c in unclaimed])
        latest = consensus.get("latest_row")
        latest_id = str(latest["id"]) if latest is not None else str(unclaimed[0]["id"])
        matched = next((c for c in unclaimed if str(c["id"]) == latest_id), unclaimed[0])
        return matched, consensus

    @staticmethod
    def _is_matrix_pair_changed(
        consensus: Mapping[str, Any],
        existing: sqlite3.Row,
        incoming: Dict[str, Any],
        *,
        resolved_phage_id: Optional[str],
        resolved_host_id: Optional[str],
    ) -> bool:
        if resolved_phage_id and str(existing["phage_sample_id"] or "").strip() != resolved_phage_id:
            return True
        if resolved_host_id and not str(existing["host_strain_id"] or "").strip():
            return True
        old_grade = str(consensus.get("spot_grade") or "").strip()
        new_grade = str(incoming.get("spot_grade") or "").strip()
        if old_grade != new_grade:
            return True
        old_score = consensus.get("lysis_score")
        new_score = incoming.get("lysis_score")
        if int(round(float(old_score or 0))) != int(round(float(new_score or 0))):
            return True
        patch = incoming.get("condition_patch")
        if isinstance(patch, Mapping):
            if "has_halo" in patch and bool(consensus.get("has_halo")) != bool(patch["has_halo"]):
                return True
            if "is_turbid" in patch and bool(consensus.get("is_turbid")) != bool(patch["is_turbid"]):
                return True
        if incoming.get("eop") is not None:
            old_eop = consensus.get("eop")
            if old_eop is None or abs(float(old_eop) - float(incoming["eop"])) > 1e-9:
                return True
        return False

    @staticmethod
    def _pick_unclaimed_row(
        candidates: Sequence[sqlite3.Row],
        claimed_ids: set[str],
        row_date: str,
    ) -> Optional[sqlite3.Row]:
        unclaimed = [c for c in candidates if str(c["id"]) not in claimed_ids]
        if not unclaimed:
            return None
        if row_date:
            same_date = [c for c in unclaimed if _normalize_assay_date_key(c["assay_date"]) == row_date]
            if same_date:
                return same_date[0]
        return unclaimed[0]

    @classmethod
    def _resolve_matched_assay_row(
        cls,
        row: Dict[str, Any],
        *,
        indexes: Dict[str, Any],
        claimed_local_ids: set[str],
        resolved_pid: str,
        resolved_hid: str,
        row_panel: str,
    ) -> Tuple[Optional[sqlite3.Row], bool]:
        """解析单条远端测定行对应的本地记录，返回 (matched_row, is_ambiguous)。"""
        ext_key = str(row.get("external_row_key") or "")
        row_date = _normalize_assay_date_key(row.get("assay_date"))
        is_multi_dated_key = "::date=" in ext_key or "::row=" in ext_key

        ext_hit = cls._pick_unclaimed_row(indexes["by_ext"].get(ext_key, ()), claimed_local_ids, row_date)
        if ext_hit is not None:
            return ext_hit, False

        rep_idx = int(row.get("replicate_index") or 1)
        pid_low = resolved_pid.lower()
        hid_low = resolved_hid.lower()
        p_name = str(row.get("phage_name") or "").strip().lower()
        h_name = str(row.get("host_name") or "").strip().lower()

        # 多日期/同日复测衍生键（::date= / ::row=）只按同日期精确索引认领未占位记录，绝不跨日期覆盖老记录
        if is_multi_dated_key:
            if not row_date:
                return None, False
            if row_panel:
                for dated_map, pk, hk in (
                    (indexes["by_panel_ids_dated"], pid_low, hid_low),
                    (indexes["by_panel_names_dated"], p_name, h_name),
                ):
                    if not pk or not hk:
                        continue
                    hit = cls._pick_unclaimed_row(
                        dated_map.get((row_panel, pk, hk, rep_idx, row_date), ()),
                        claimed_local_ids,
                        row_date,
                    )
                    if hit is not None:
                        return hit, False
            elif pid_low and hid_low:
                hit = cls._pick_unclaimed_row(
                    indexes["by_ids_global_dated"].get((pid_low, hid_low, rep_idx, row_date), ()),
                    claimed_local_ids,
                    row_date,
                )
                if hit is not None:
                    return hit, False
            return None, False

        if row_panel:
            for idx_map, ambig_set, pk, hk in (
                (indexes["by_panel_ids"], indexes["ambig_panel_ids"], pid_low, hid_low),
                (indexes["by_panel_names"], indexes["ambig_panel_names"], p_name, h_name),
            ):
                if not pk or not hk:
                    continue
                pair_key = (row_panel, pk, hk, rep_idx)
                if pair_key in ambig_set:
                    return None, True
                candidate = idx_map.get(pair_key)
                if candidate is not None and str(candidate["id"]) not in claimed_local_ids:
                    return candidate, False
            return None, False

        if pid_low and hid_low:
            ids_key = (pid_low, hid_low, rep_idx)
            if ids_key in indexes["ambig_ids_global"]:
                return None, True
            candidate = indexes["by_ids_global"].get(ids_key)
            if candidate is not None and str(candidate["id"]) not in claimed_local_ids:
                return candidate, False
        return None, False

    def _classify_assay_diff_detailed(
        self,
        conn: sqlite3.Connection,
        rows: List[Dict[str, Any]],
        panel_id: Optional[str],
    ) -> Tuple[List[Tuple[str, Optional[str], Dict[str, Any]]], Dict[str, int], set[str]]:
        """比对在线表行与本地测定：优先按 external_row_key，其次按「面板 + 噬菌体 + 宿主 + 复孔」，
        返回差异清单、计数摘要及真正存在字段变动的测定 ID 集合。"""
        sample_lookup, species_by_id = self._lookup_sample_ids_and_species(conn)
        panel_lookup: Dict[str, str] = {}
        for panel_row in conn.execute("SELECT id, name FROM matching_panels").fetchall():
            if panel_row["name"]:
                panel_lookup[str(panel_row["name"]).strip()] = str(panel_row["id"])

        indexes = self._build_assay_match_indexes(conn)
        items: List[Tuple[str, Optional[str], Dict[str, Any]]] = []
        changed_ids: set[str] = set()
        claimed_local_ids: set[str] = set()
        counts = {
            "new": 0,
            "update": 0,
            "conflict": 0,
            "skip": 0,
            "unchanged": 0,
            "field_changed": 0,
            "ambiguous_duplicate": 0,
        }
        for row in rows:
            p_code = str(row.get("phage_code") or "").strip().lower()
            p_name = str(row.get("phage_name") or "").strip().lower()
            h_code = str(row.get("host_code") or "").strip().lower()
            h_name = str(row.get("host_name") or "").strip().lower()
            resolved_pid = sample_lookup.get(p_code) or sample_lookup.get(p_name) or ""
            resolved_hid = sample_lookup.get(h_code) or sample_lookup.get(h_name) or ""
            resolved_species = species_by_id.get(resolved_hid) if resolved_hid else None
            row_panel = str(panel_id or "").strip() or panel_lookup.get(str(row.get("panel_name") or "").strip(), "")

            if row.get("_from_matrix"):
                matched_row, consensus = self._resolve_matrix_consensus_target(
                    row,
                    indexes=indexes,
                    claimed_local_ids=claimed_local_ids,
                    resolved_pid=resolved_pid,
                    resolved_hid=resolved_hid,
                    row_panel=row_panel,
                )
                if matched_row is not None and consensus is not None:
                    matched_id = str(matched_row["id"])
                    claimed_local_ids.add(matched_id)
                    counts["conflict"] += 1
                    if self._is_matrix_pair_changed(
                        consensus,
                        matched_row,
                        row,
                        resolved_phage_id=resolved_pid or None,
                        resolved_host_id=resolved_hid or None,
                    ):
                        changed_ids.add(matched_id)
                        counts["field_changed"] += 1
                    else:
                        counts["unchanged"] += 1
                    items.append(("conflict", matched_id, row))
                else:
                    counts["new"] += 1
                    items.append(("new", None, row))
                continue

            matched_row, ambiguous = self._resolve_matched_assay_row(
                row,
                indexes=indexes,
                claimed_local_ids=claimed_local_ids,
                resolved_pid=resolved_pid,
                resolved_hid=resolved_hid,
                row_panel=row_panel,
            )
            if ambiguous:
                counts["ambiguous_duplicate"] += 1
                counts["skip"] += 1
                items.append(("skip", None, row))
                continue
            if matched_row is not None:
                matched_id = str(matched_row["id"])
                claimed_local_ids.add(matched_id)
                counts["conflict"] += 1
                if self._is_assay_row_changed(
                    matched_row,
                    row,
                    resolved_species=resolved_species,
                    resolved_phage_id=resolved_pid or None,
                    resolved_host_id=resolved_hid or None,
                ):
                    changed_ids.add(matched_id)
                    counts["field_changed"] += 1
                else:
                    counts["unchanged"] += 1
                items.append(("conflict", matched_id, row))
            else:
                counts["new"] += 1
                items.append(("new", None, row))
        return items, counts, changed_ids

    def preview_sync(
        self,
        connector_id: str,
        *,
        sheet_id: Optional[str] = None,
        target_type: Optional[str] = None,
        layout_mode: str = "long_table",
        mapping: Optional[Dict[str, Any]] = None,
        conflict_strategy: str = "overwrite_remote",
        panel_id: Optional[str] = None,
        raw_text: Optional[str] = None,
        limit: int = 200,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """拉取远端/本地数据并生成字段归一化与本地冲突比对预览（不修改数据库）。"""
        del conflict_strategy
        _rec, dataset, resolved_target, normalized, clean_stats = self._fetch_and_normalize_detailed(
            connector_id,
            sheet_id=sheet_id,
            target_type=target_type,
            layout_mode=layout_mode,
            mapping=mapping,
            panel_id=panel_id,
            raw_text=raw_text,
            force_refresh=force_refresh,
        )
        conn = self._connect()
        try:
            if resolved_target == "strain_records":
                diff_items, counts, _changed, _meta = self._classify_strain_diff_detailed(conn, normalized)
                missing_plan = self._plan_missing_remote_actions(
                    conn,
                    connector_id,
                    sheet_id=sheet_id,
                    diff_items=diff_items,
                    normalized_count=len(normalized),
                )
                counts["deleted"] = len(missing_plan["deletable"])
                counts["missing_protected"] = len(missing_plan["protected"])
                counts["deletion_guard_triggered"] = 1 if missing_plan["guard_triggered"] else 0
            else:
                diff_items, counts = self._classify_assay_diff(conn, normalized, panel_id)
                missing_plan = {"deletable": [], "protected": [], "guard_triggered": False}
        finally:
            conn.close()

        fingerprint = compute_normalized_fingerprint(normalized, target_type=resolved_target)
        preview_items = [
            {"status": status, "matched_id": mid, **row}
            for status, mid, row in diff_items[: max(1, limit)]
        ]
        if resolved_target == "strain_records" and len(preview_items) < max(1, limit):
            for del_rec in missing_plan["deletable"]:
                if len(preview_items) >= max(1, limit):
                    break
                preview_items.append(
                    {
                        "status": "delete",
                        "matched_id": str(del_rec["id"]),
                        "sample_code": del_rec["sample_code"] or "",
                        "name": del_rec["name"] or "",
                        "species": del_rec["species"] or "",
                        "position": del_rec["position"] or "",
                    }
                )
            for prot_rec in missing_plan["protected"]:
                if len(preview_items) >= max(1, limit):
                    break
                preview_items.append(
                    {
                        "status": "missing_protected",
                        "matched_id": str(prot_rec["id"]),
                        "sample_code": prot_rec["sample_code"] or "",
                        "name": prot_rec["name"] or "",
                        "species": prot_rec["species"] or "",
                        "position": prot_rec["position"] or "",
                    }
                )
        return {
            "connector_id": connector_id,
            "target_type": resolved_target,
            "layout_mode": layout_mode,
            "total_rows": len(normalized),
            "counts": counts,
            "cleaned_stats": clean_stats,
            "fingerprint": fingerprint,
            "headers": dataset.headers,
            "sample_rows": dataset.rows[:20],
            "normalized_preview": preview_items,
            "dataset_meta": {
                "source_label": dataset.source_label,
                "source_url": dataset.source_url,
                "fetched_at": dataset.fetched_at,
                "raw_row_count": len(dataset.rows),
            },
        }

    @staticmethod
    def _collect_empty_shell_candidates(
        conn: sqlite3.Connection,
        connector_id: str,
        seen: set[str],
    ) -> List[Tuple[str, str, str]]:
        """筛选归属指定连接器、未在本轮同步出现且无任何业务内容的空壳记录。"""
        candidates: List[Tuple[str, str, str]] = []
        rows = conn.execute(
            """
            SELECT id, name, accession, species, strain, source, host, collection_date,
                   country, sequence, freezer_id, shelf_id, cabinet_id, drawer_id,
                   sample_code, code_source, code_species, code_passage, metadata
            FROM records
            """
        ).fetchall()
        for rec in rows:
            rid = str(rec["id"])
            if rid in seen or not rec["metadata"]:
                continue
            try:
                loaded_meta = json.loads(rec["metadata"])
            except json.JSONDecodeError:
                continue
            if not isinstance(loaded_meta, dict):
                continue
            remote_sync = loaded_meta.get("remoteSync")
            if not isinstance(remote_sync, dict) or remote_sync.get("connectorId") != connector_id:
                continue
            if not is_empty_shell_strain_record(dict(rec)):
                continue
            sample_code = "" if rec["sample_code"] is None else str(rec["sample_code"]).strip()
            name = "" if rec["name"] is None else str(rec["name"]).strip()
            candidates.append((rid, sample_code, name))
        return candidates

    @staticmethod
    def _query_referenced_values(
        conn: sqlite3.Connection,
        existing_tables: set[str],
        table_name: str,
        columns: Tuple[str, ...],
        values: List[str],
        *,
        extra_where: str = "",
    ) -> set[str]:
        """分片查询关联表中已引用的 ID 或名称标识，避免超出 SQLite 参数上限。"""
        if table_name not in existing_tables or not values:
            return set()
        found: set[str] = set()
        select_clause = ", ".join(columns)
        for idx in range(0, len(values), 200):
            chunk = values[idx : idx + 200]
            placeholders = ", ".join(["?"] * len(chunk))
            predicates = " OR ".join(f"{col} IN ({placeholders})" for col in columns)
            where_sql = f"({predicates})" if extra_where else predicates
            if extra_where:
                where_sql = f"{extra_where} AND {where_sql}"
            params = tuple(chunk) * len(columns)
            for row in conn.execute(
                f"SELECT {select_clause} FROM {table_name} WHERE {where_sql}",
                params,
            ).fetchall():
                for col_idx in range(len(columns)):
                    val = row[col_idx]
                    if val:
                        found.add(str(val).strip())
        return found

    def _collect_external_sequence_refs(
        self,
        cand_ids: List[str],
        cand_codes: List[str],
    ) -> Tuple[set[str], set[str]]:
        """只读检查同目录 sequences.db 是否存在与候选空壳关联的序列记录。"""
        seq_db_path = self.db_path.parent / "sequences.db"
        if not seq_db_path.is_file():
            return set(), set()
        seq_conn = sqlite3.connect(f"{seq_db_path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            tables = {
                str(r[0])
                for r in seq_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            ref_ids = self._query_referenced_values(seq_conn, tables, "sequences", ("sample_id",), cand_ids)
            ref_codes = self._query_referenced_values(seq_conn, tables, "sequences", ("sample_code",), cand_codes)
            return ref_ids, ref_codes
        finally:
            seq_conn.close()

    @staticmethod
    def _fetch_full_records_by_ids(
        conn: sqlite3.Connection,
        record_ids: Sequence[str],
    ) -> Dict[str, Dict[str, Any]]:
        """按 ID 批量读取 records 全列字典，分片规避 SQLite 占位符数量上限。"""
        unique_ids = [rid for rid in dict.fromkeys(str(x).strip() for x in record_ids) if rid]
        if not unique_ids:
            return {}
        result: Dict[str, Dict[str, Any]] = {}
        chunk_size = 400
        for idx in range(0, len(unique_ids), chunk_size):
            batch = unique_ids[idx : idx + chunk_size]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(f"SELECT * FROM records WHERE id IN ({placeholders})", batch).fetchall()
            for rec in rows:
                row_dict = dict(rec)
                result[str(row_dict["id"])] = row_dict
        return result

    def _prune_empty_remote_shell_records_with_conn(
        self,
        conn: sqlite3.Connection,
        connector_id: str,
        seen_record_ids: Optional[set[str]] = None,
        *,
        touched_cloud_targets: Optional[set[str]] = None,
    ) -> int:
        """安全清理归属指定连接器且零引用的远端空壳预留行。"""
        candidates = self._collect_empty_shell_candidates(conn, connector_id, seen_record_ids or set())
        if not candidates:
            return 0

        existing_tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        cand_ids = [item[0] for item in candidates]
        cand_codes = sorted({item[1] for item in candidates if item[1]})
        cand_tokens = sorted({tok for item in candidates for tok in (item[1], item[2]) if tok})

        referenced_ids: set[str] = set()
        referenced_tokens: set[str] = set()
        referenced_ids |= self._query_referenced_values(
            conn, existing_tables, "phage_host_assays", ("phage_sample_id", "host_strain_id"), cand_ids
        )
        referenced_tokens |= self._query_referenced_values(
            conn, existing_tables, "phage_host_assays", ("phage_name", "host_name"), cand_tokens
        )
        for tbl, col in (("sample_analysis_links", "sample_id"), ("sample_batches", "sample_id")):
            referenced_ids |= self._query_referenced_values(conn, existing_tables, tbl, (col,), cand_ids)
        referenced_ids |= self._query_referenced_values(
            conn, existing_tables, "biobank_attachments", ("entity_id",), cand_ids, extra_where="entity_type = 'sample'"
        )
        referenced_ids |= self._query_referenced_values(
            conn, existing_tables, "preservation_batch_items", ("record_id",), cand_ids
        )
        referenced_tokens |= self._query_referenced_values(
            conn, existing_tables, "preservation_batch_items", ("sample_code",), cand_codes
        )

        ext_ids, ext_tokens = self._collect_external_sequence_refs(cand_ids, cand_codes)
        referenced_ids |= ext_ids
        referenced_tokens |= ext_tokens

        deletable_ids = [
            rid
            for rid, sample_code, name in candidates
            if rid not in referenced_ids
            and not (sample_code and sample_code in referenced_tokens)
            and not (name and name in referenced_tokens)
        ]
        if not deletable_ids:
            return 0

        old_deleted_map = self._fetch_full_records_by_ids(conn, deletable_ids)
        conn.executemany("DELETE FROM records WHERE id = ?", [(rid,) for rid in deletable_ids])
        if old_deleted_map:
            from src.backend.services.cloud_db import write_hooks

            targets = write_hooks.record_samples_delete_in_tx(conn, list(old_deleted_map.values()))
            if touched_cloud_targets is not None:
                touched_cloud_targets.update(targets)
        logger.info("已安全清理连接器 %s 的远端空壳预留行: %d 条", connector_id, len(deletable_ids))
        return len(deletable_ids)

    def prune_empty_remote_shell_records(
        self,
        connector_id: str,
        seen_record_ids: Optional[set[str]] = None,
    ) -> int:
        """安全删除归属指定连接器、无任何外部引用且满足空壳判定的存量预留记录。"""
        conn = self._connect()
        try:
            touched_targets: set[str] = set()
            deleted = self._prune_empty_remote_shell_records_with_conn(
                conn,
                connector_id,
                seen_record_ids=seen_record_ids,
                touched_cloud_targets=touched_targets,
            )
            if deleted > 0:
                conn.commit()
                if touched_targets:
                    from src.backend.services.cloud_db import write_hooks

                    write_hooks.emit_after_commit(sorted(touched_targets))
            return deleted
        finally:
            conn.close()

    @staticmethod
    def _record_belongs_to_sheet(
        rec_meta: Dict[str, Any],
        rec: sqlite3.Row,
        sheet_id: Optional[str],
    ) -> bool:
        if not sheet_id or sheet_id == ALL_STRAIN_SHEETS_ID:
            return True
        target = str(sheet_id).strip()
        target_upper = target.upper()
        raw_rs = rec_meta.get("remoteSync")
        remote_sync: Dict[str, Any] = raw_rs if isinstance(raw_rs, dict) else {}
        sync_sheet = str(remote_sync.get("sheetId") or "").strip()
        source_sheet = str(rec_meta.get("sourceSheet") or "").strip()
        remote_sheet = str(rec_meta.get("remoteSheet") or "").strip()
        if target in {sync_sheet, source_sheet, remote_sheet}:
            return True
        if sync_sheet and sync_sheet != ALL_STRAIN_SHEETS_ID:
            return False
        rec_genus = str(rec["code_genus"] or "").strip().upper()
        if rec_genus and (rec_genus == target_upper or (target == "杂菌" and rec_genus == "ZJ")):
            return True
        return False

    def _collect_strong_asset_refs(
        self,
        conn: sqlite3.Connection,
        candidates: List[sqlite3.Row],
    ) -> Tuple[set[str], set[str]]:
        """仅收集不可轻易自动删库的科研强资产引用（序列库、配型谱与分析关联）。"""
        if not candidates:
            return set(), set()
        existing_tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        cand_ids = [str(r["id"]) for r in candidates]
        cand_codes = sorted({str(r["sample_code"] or "").strip() for r in candidates if r["sample_code"]})
        cand_tokens = sorted(
            {
                tok
                for r in candidates
                for tok in (str(r["sample_code"] or "").strip(), str(r["name"] or "").strip())
                if tok
            }
        )
        ref_ids: set[str] = set()
        ref_tokens: set[str] = set()
        ref_ids |= self._query_referenced_values(
            conn, existing_tables, "phage_host_assays", ("phage_sample_id", "host_strain_id"), cand_ids
        )
        ref_tokens |= self._query_referenced_values(
            conn, existing_tables, "phage_host_assays", ("phage_name", "host_name"), cand_tokens
        )
        ref_ids |= self._query_referenced_values(
            conn, existing_tables, "sample_analysis_links", ("sample_id",), cand_ids
        )
        ref_ids |= self._query_referenced_values(
            conn, existing_tables, "biobank_attachments", ("entity_id",), cand_ids, extra_where="entity_type = 'sample'"
        )
        ext_ids, ext_tokens = self._collect_external_sequence_refs(cand_ids, cand_codes)
        ref_ids |= ext_ids
        ref_tokens |= ext_tokens
        for rec in candidates:
            if str(rec["sequence"] or "").strip():
                ref_ids.add(str(rec["id"]))
        return ref_ids, ref_tokens

    def _plan_missing_remote_actions(
        self,
        conn: sqlite3.Connection,
        connector_id: str,
        *,
        sheet_id: Optional[str],
        diff_items: List[Tuple[str, Optional[str], Dict[str, Any]]],
        normalized_count: int,
        delete_missing_mode: str = "prune_unreferenced",
    ) -> Dict[str, Any]:
        seen_ids = {mid for _st, mid, _r in diff_items if mid}
        seen_codes = {
            str(r.get("sample_code") or "").strip().upper()
            for _st, _mid, r in diff_items
            if r.get("sample_code")
        }
        return self._plan_missing_remote_actions_from_sets(
            conn,
            connector_id,
            sheet_id=sheet_id,
            seen_ids=seen_ids,
            seen_codes=seen_codes,
            normalized_count=normalized_count,
            delete_missing_mode=delete_missing_mode,
        )

    def _apply_missing_remote_actions_with_conn(
        self,
        conn: sqlite3.Connection,
        connector_id: str,
        *,
        sheet_id: Optional[str],
        seen_record_ids: set[str],
        seen_codes_upper: set[str],
        now: str,
        normalized_count: int,
        delete_missing_mode: str,
        touched_cloud_targets: Optional[set[str]] = None,
    ) -> Tuple[int, int, int, List[str], bool]:
        pruned_empty = self._prune_empty_remote_shell_records_with_conn(
            conn,
            connector_id,
            seen_record_ids=seen_record_ids,
            touched_cloud_targets=touched_cloud_targets,
        )
        plan = self._plan_missing_remote_actions_from_sets(
            conn,
            connector_id,
            sheet_id=sheet_id,
            seen_ids=seen_record_ids,
            seen_codes=seen_codes_upper,
            normalized_count=normalized_count,
            delete_missing_mode=delete_missing_mode,
        )
        if plan["guard_triggered"]:
            return 0, 0, pruned_empty, [], True

        deletable = plan["deletable"]
        protected = plan["protected"]
        deleted_count = 0
        if deletable:
            deletable_ids = [str(r["id"]) for r in deletable]
            old_deleted_map = self._fetch_full_records_by_ids(conn, deletable_ids)
            conn.executemany("DELETE FROM records WHERE id = ?", [(rid,) for rid in deletable_ids])
            deleted_count = len(deletable)
            if old_deleted_map:
                from src.backend.services.cloud_db import write_hooks

                targets = write_hooks.record_samples_delete_in_tx(conn, list(old_deleted_map.values()))
                if touched_cloud_targets is not None:
                    touched_cloud_targets.update(targets)

        missing_marked = 0
        protected_codes: List[str] = []
        marked_ids: List[str] = []
        old_marked_map: Dict[str, Dict[str, Any]] = {}
        if protected:
            old_marked_map = self._fetch_full_records_by_ids(conn, [str(r["id"]) for r in protected])
        for rec in protected:
            rid = str(rec["id"])
            code_label = str(rec["sample_code"] or rec["name"] or rid).strip()
            protected_codes.append(code_label)
            try:
                loaded = json.loads(rec["metadata"] or "{}")
            except json.JSONDecodeError:
                continue
            remote_sync = loaded.get("remoteSync")
            if isinstance(remote_sync, dict) and not remote_sync.get("missingFromRemote"):
                remote_sync["missingFromRemote"] = True
                remote_sync["missingDetectedAt"] = now
                conn.execute(
                    "UPDATE records SET metadata = ? WHERE id = ?",
                    (json.dumps(loaded, ensure_ascii=False), rid),
                )
                marked_ids.append(rid)
                missing_marked += 1
        if marked_ids:
            from src.backend.services.cloud_db import write_hooks

            new_marked_map = self._fetch_full_records_by_ids(conn, marked_ids)
            targets = write_hooks.record_samples_upsert_in_tx(
                conn,
                old_rows_by_id={rid: old_marked_map[rid] for rid in marked_ids if rid in old_marked_map},
                new_rows=[new_marked_map[rid] for rid in marked_ids if rid in new_marked_map],
            )
            if touched_cloud_targets is not None:
                touched_cloud_targets.update(targets)
        return deleted_count, missing_marked, pruned_empty, protected_codes, False

    def _plan_missing_remote_actions_from_sets(
        self,
        conn: sqlite3.Connection,
        connector_id: str,
        *,
        sheet_id: Optional[str],
        seen_ids: set[str],
        seen_codes: set[str],
        normalized_count: int,
        delete_missing_mode: str = "prune_unreferenced",
    ) -> Dict[str, Any]:
        missing_rows: List[sqlite3.Row] = []
        for rec in conn.execute(
            """
            SELECT id, name, accession, species, strain, source, host, collection_date,
                   country, sequence, freezer_id, shelf_id, cabinet_id, drawer_id, position,
                   sample_code, code_source, code_species, code_genus, code_passage, metadata
            FROM records
            """
        ).fetchall():
            rid = str(rec["id"])
            if rid in seen_ids:
                continue
            code_upper = str(rec["sample_code"] or "").strip().upper()
            if code_upper and code_upper in seen_codes:
                continue
            if is_empty_shell_strain_record(dict(rec)):
                continue
            raw_meta = rec["metadata"]
            if not raw_meta:
                continue
            try:
                loaded = json.loads(raw_meta)
            except json.JSONDecodeError:
                continue
            if not isinstance(loaded, dict):
                continue
            remote_sync = loaded.get("remoteSync")
            if not isinstance(remote_sync, dict) or remote_sync.get("connectorId") != connector_id:
                continue
            if not self._record_belongs_to_sheet(loaded, rec, sheet_id):
                continue
            missing_rows.append(rec)

        if not missing_rows:
            return {"deletable": [], "protected": [], "guard_triggered": False}
        if normalized_count == 0:
            logger.warning(
                "连接器 %s 本轮同步有效数据 0 条却存在 %d 条本地归属记录，触发防误清空保护跳过删除。",
                connector_id,
                len(missing_rows),
            )
            return {"deletable": [], "protected": [], "guard_triggered": True}
        if delete_missing_mode == "force_delete":
            return {"deletable": missing_rows, "protected": [], "guard_triggered": False}
        if delete_missing_mode == "mark_only":
            return {"deletable": [], "protected": missing_rows, "guard_triggered": False}

        ref_ids, ref_tokens = self._collect_strong_asset_refs(conn, missing_rows)
        deletable: List[sqlite3.Row] = []
        protected: List[sqlite3.Row] = []
        for rec in missing_rows:
            rid = str(rec["id"])
            s_code = str(rec["sample_code"] or "").strip()
            s_name = str(rec["name"] or "").strip()
            has_local_edits = has_unsynced_local_strain_changes(rec)
            is_protected = (
                has_local_edits
                or rid in ref_ids
                or (bool(s_code) and s_code in ref_tokens)
                or (bool(s_name) and s_name in ref_tokens)
            )
            if is_protected:
                protected.append(rec)
            else:
                deletable.append(rec)
        return {"deletable": deletable, "protected": protected, "guard_triggered": False}

    @staticmethod
    def _apply_safe_merge_strain_row(
        conn: sqlite3.Connection,
        *,
        matched_id: str,
        existing_row: Mapping[str, Any],
        incoming_row: Dict[str, Any],
        connector_id: str,
        sheet_id: Optional[str],
        now: str,
    ) -> Tuple[bool, int, List[Dict[str, Any]]]:
        """对单条台账记录执行字段级三方安全合并，返回 (has_update, preserved_local_fields_cnt, conflicts)。"""
        baseline = read_baseline_fields_from_meta(existing_row.get("metadata"))
        res = merge_three_way_strain_pull(
            existing_row=existing_row,
            incoming_row=incoming_row,
            baseline_fields=baseline,
        )
        updated_fields: List[str] = res["updated_fields"]
        preserved_fields: List[str] = res["preserved_local_fields"]
        conflicts: List[Dict[str, Any]] = res["conflicts"]
        merged_meta = merge_strain_metadata(
            res["merged_meta"],
            None,
            connector_id=connector_id,
            sheet_id=sheet_id,
            synced_at=now,
            missing_from_remote=False,
            baseline_fields=res["new_baseline"],
        )
        sc = res["merged_scalars"]
        old_rs = (
            existing_row.get("metadata")
            and isinstance(existing_row.get("metadata"), str)
            and '"missingFromRemote": true' in str(existing_row.get("metadata")).lower()
        )
        if not updated_fields and not old_rs and baseline is not None:
            return False, len(preserved_fields), conflicts

        incoming_seq_type = sc.get("sequence_type")
        conn.execute(
            """
            UPDATE records
            SET name = ?, species = ?, strain = ?, sample_type = ?,
                sequence_type = CASE
                    WHEN ? IS NOT NULL THEN ?
                    WHEN COALESCE(TRIM(sequence), '') != '' THEN sequence_type
                    ELSE NULL
                END,
                host = ?, source = ?, accession = COALESCE(?, accession),
                collection_date = ?, country = ?,
                sequence = COALESCE(?, sequence),
                box_id = CASE
                    WHEN TRIM(COALESCE(freezer_id, '')) != '' THEN box_id
                    ELSE ?
                END,
                position = ?,
                sample_code = COALESCE(?, sample_code),
                code_source = ?,
                code_category = ?,
                code_genus = ?,
                code_serial = ?,
                metadata = ?
            WHERE id = ?
            """,
            (
                sc["name"],
                sc["species"],
                sc["strain"],
                sc["sample_type"],
                incoming_seq_type,
                incoming_seq_type,
                sc["host"],
                sc["source"],
                sc["accession"],
                sc["collection_date"],
                sc["country"],
                sc["sequence"],
                sc.get("box_id"),
                sc.get("position"),
                sc["sample_code"],
                sc.get("code_source"),
                sc.get("code_category"),
                sc.get("code_genus"),
                sc.get("code_serial"),
                json.dumps(merged_meta, ensure_ascii=False),
                matched_id,
            ),
        )
        return bool(updated_fields or old_rs), len(preserved_fields), conflicts

    def _overwrite_existing_strain_row(
        self,
        conn: sqlite3.Connection,
        *,
        matched_id: str,
        raw_old_meta: Any,
        row: Dict[str, Any],
        connector_id: str,
        sheet_id: Optional[str],
        now: str,
    ) -> None:
        """按远端覆盖策略更新一条存量菌株记录，并保留本地冻存盒坐标元数据。"""
        incoming_baseline = extract_strain_baseline_fields(row)
        merged_meta = merge_strain_metadata(
            raw_old_meta,
            row.get("metadata") if isinstance(row.get("metadata"), dict) else {},
            connector_id=connector_id,
            sheet_id=sheet_id,
            synced_at=now,
            missing_from_remote=False,
            baseline_fields=incoming_baseline,
        )
        old_meta_dict: Dict[str, Any] = {}
        if isinstance(raw_old_meta, dict):
            old_meta_dict = raw_old_meta
        elif isinstance(raw_old_meta, str) and raw_old_meta.strip():
            try:
                parsed_old_meta = json.loads(raw_old_meta)
                if isinstance(parsed_old_meta, dict):
                    old_meta_dict = parsed_old_meta
            except json.JSONDecodeError as exc:
                logger.debug("解析存量记录 %s metadata 失败: %s", matched_id, exc)
        for protected_key in ("physicalBoxId", "tubeSlots"):
            if protected_key in old_meta_dict and old_meta_dict[protected_key] not in (None, "", []):
                merged_meta[protected_key] = old_meta_dict[protected_key]

        incoming_seq_type = row.get("sequence_type")
        conn.execute(
            """
            UPDATE records
            SET name = ?, species = ?, strain = ?, sample_type = ?,
                sequence_type = CASE
                    WHEN ? IS NOT NULL THEN ?
                    WHEN COALESCE(TRIM(sequence), '') != '' THEN sequence_type
                    ELSE NULL
                END,
                host = ?, source = ?, accession = COALESCE(?, accession),
                collection_date = ?, country = ?,
                sequence = COALESCE(?, sequence),
                box_id = CASE
                    WHEN TRIM(COALESCE(freezer_id, '')) != '' THEN box_id
                    ELSE ?
                END,
                position = ?,
                sample_code = COALESCE(?, sample_code),
                code_source = ?,
                code_category = ?,
                code_genus = ?,
                code_serial = ?,
                metadata = ?
            WHERE id = ?
            """,
            (
                row["name"],
                row["species"],
                row["strain"],
                row["sample_type"],
                incoming_seq_type,
                incoming_seq_type,
                row["host"],
                row["source"],
                row["accession"],
                row["collection_date"],
                row["country"],
                row["sequence"],
                row.get("box_id"),
                row.get("position"),
                row["sample_code"],
                row.get("code_source"),
                row.get("code_category"),
                row.get("code_genus"),
                row.get("code_serial"),
                json.dumps(merged_meta, ensure_ascii=False),
                matched_id,
            ),
        )

    def _apply_strain_records(
        self,
        conn: sqlite3.Connection,
        diff_items: List[Tuple[str, Optional[str], Dict[str, Any]]],
        strategy: str,
        now: str,
        *,
        connector_id: str,
        sheet_id: Optional[str] = None,
        changed_ids: Optional[set[str]] = None,
        existing_meta_by_id: Optional[Dict[str, Any]] = None,
        skip_unchanged_rows: bool = False,
        mark_missing_for_connector: bool = False,
        delete_missing_mode: str = "prune_unreferenced",
        touched_cloud_targets: Optional[set[str]] = None,
        extra_out: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, int, int, int, int, int, int, List[str], bool]:
        inserted = updated = conflict = skipped = 0
        preserved_local_rows = 0
        conflict_details: List[Dict[str, Any]] = []
        seen_record_ids: set[str] = set()
        seen_codes_upper: set[str] = set()
        meta_map = existing_meta_by_id or {}
        candidate_update_ids = [
            matched_id
            for status, matched_id, _row in diff_items
            if status == "conflict"
            and strategy in {"overwrite_remote", "safe_merge"}
            and matched_id
            and not (skip_unchanged_rows and changed_ids is not None and matched_id not in changed_ids)
        ]
        old_rows_by_id = self._fetch_full_records_by_ids(conn, candidate_update_ids)
        upserted_record_ids: List[str] = []

        for status, matched_id, row in diff_items:
            if row.get("sample_code"):
                seen_codes_upper.add(str(row["sample_code"]).strip().upper())
            if status == "conflict":
                if matched_id:
                    seen_record_ids.add(matched_id)
                if strategy == "keep_local":
                    conflict += 1
                    skipped += 1
                    continue
                if strategy == "safe_merge" and matched_id:
                    if skip_unchanged_rows and changed_ids is not None and matched_id not in changed_ids:
                        skipped += 1
                        continue
                    existing_full = old_rows_by_id.get(matched_id)
                    if existing_full is not None:
                        did_update, preserved_cnt, row_conflicts = self._apply_safe_merge_strain_row(
                            conn,
                            matched_id=matched_id,
                            existing_row=existing_full,
                            incoming_row=row,
                            connector_id=connector_id,
                            sheet_id=sheet_id,
                            now=now,
                        )
                        if preserved_cnt > 0:
                            preserved_local_rows += 1
                        if row_conflicts:
                            conflict += 1
                            if len(conflict_details) < 50:
                                conflict_details.extend(row_conflicts[: max(0, 50 - len(conflict_details))])
                        if did_update:
                            upserted_record_ids.append(matched_id)
                            updated += 1
                        else:
                            skipped += 1
                        continue
                if strategy == "overwrite_remote" and matched_id:
                    if skip_unchanged_rows and changed_ids is not None and matched_id not in changed_ids:
                        skipped += 1
                        continue
                    self._overwrite_existing_strain_row(
                        conn,
                        matched_id=matched_id,
                        raw_old_meta=meta_map.get(matched_id),
                        row=row,
                        connector_id=connector_id,
                        sheet_id=sheet_id,
                        now=now,
                    )
                    upserted_record_ids.append(matched_id)
                    updated += 1
                    continue

            if is_empty_shell_strain_record(row):
                skipped += 1
                continue

            new_id = f"rec_{uuid.uuid4().hex[:12]}"
            seen_record_ids.add(new_id)
            incoming_baseline = extract_strain_baseline_fields(row)
            merged_meta = merge_strain_metadata(
                None,
                row.get("metadata") if isinstance(row.get("metadata"), dict) else {},
                connector_id=connector_id,
                sheet_id=sheet_id,
                synced_at=now,
                missing_from_remote=False,
                baseline_fields=incoming_baseline,
            )
            conn.execute(
                """
                INSERT INTO records (
                    id, name, accession, species, strain, sample_type, sequence_type,
                    source, host, collection_date, box_id, position,
                    sample_code, code_source, code_category, code_genus, code_serial,
                    sequence, country, metadata, added_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    row["name"],
                    row["accession"],
                    row["species"],
                    row["strain"],
                    row["sample_type"],
                    row.get("sequence_type"),
                    row["source"],
                    row["host"],
                    row["collection_date"],
                    row.get("box_id"),
                    row.get("position"),
                    row["sample_code"],
                    row.get("code_source"),
                    row.get("code_category"),
                    row.get("code_genus"),
                    row.get("code_serial"),
                    row["sequence"],
                    row["country"],
                    json.dumps(merged_meta, ensure_ascii=False),
                    now,
                ),
            )
            upserted_record_ids.append(new_id)
            inserted += 1

        if upserted_record_ids:
            from src.backend.services.cloud_db import write_hooks

            new_rows_map = self._fetch_full_records_by_ids(conn, upserted_record_ids)
            ordered_new_rows = [new_rows_map[rid] for rid in dict.fromkeys(upserted_record_ids) if rid in new_rows_map]
            targets = write_hooks.record_samples_upsert_in_tx(
                conn,
                old_rows_by_id=old_rows_by_id,
                new_rows=ordered_new_rows,
            )
            if touched_cloud_targets is not None:
                touched_cloud_targets.update(targets)

        deleted_count = missing_marked = pruned_empty = 0
        protected_missing_codes: List[str] = []
        guard_triggered = False
        if mark_missing_for_connector:
            (
                deleted_count,
                missing_marked,
                pruned_empty,
                protected_missing_codes,
                guard_triggered,
            ) = self._apply_missing_remote_actions_with_conn(
                conn,
                connector_id,
                sheet_id=sheet_id,
                seen_record_ids=seen_record_ids,
                seen_codes_upper=seen_codes_upper,
                now=now,
                normalized_count=len(diff_items),
                delete_missing_mode=delete_missing_mode,
                touched_cloud_targets=touched_cloud_targets,
            )

        if extra_out is not None:
            extra_out["preserved_local_count"] = preserved_local_rows
            extra_out["conflict_details"] = conflict_details

        return (
            inserted,
            updated,
            conflict,
            skipped,
            missing_marked,
            pruned_empty,
            deleted_count,
            protected_missing_codes,
            guard_triggered,
        )

    def _lookup_sample_ids_and_species(
        self, conn: sqlite3.Connection
    ) -> Tuple[Dict[str, str], Dict[str, str]]:
        """按 sample_code -> accession -> name 优先级构建大小写不敏感索引与物种映射。"""
        by_code: Dict[str, str] = {}
        by_acc: Dict[str, str] = {}
        by_name: Dict[str, str] = {}
        species_by_id: Dict[str, str] = {}
        for rec in conn.execute("SELECT id, name, sample_code, accession, species FROM records").fetchall():
            rid = str(rec["id"])
            if rec["species"]:
                species_by_id[rid] = str(rec["species"]).strip()
            if rec["sample_code"]:
                by_code[str(rec["sample_code"]).strip().lower()] = rid
            if rec["accession"]:
                by_acc[str(rec["accession"]).strip().lower()] = rid
            if rec["name"]:
                by_name[str(rec["name"]).strip().lower()] = rid
        lookup: Dict[str, str] = {}
        lookup.update(by_name)
        lookup.update(by_acc)
        lookup.update(by_code)
        return lookup, species_by_id

    def _lookup_sample_ids(self, conn: sqlite3.Connection) -> Dict[str, str]:
        lookup, _ = self._lookup_sample_ids_and_species(conn)
        return lookup

    def _collect_scoped_missing_assay_ids(
        self,
        conn: sqlite3.Connection,
        *,
        connector_id: str,
        panel_id: Optional[str],
        sheet_id: Optional[str],
        seen_assay_ids: set[str],
    ) -> List[str]:
        if panel_id:
            cand_rows = conn.execute(
                """
                SELECT id, phage_sample_id, phage_name, host_strain_id, host_name, host_species
                FROM phage_host_assays
                WHERE source_connector_id = ? AND panel_id = ?
                """,
                (connector_id, panel_id),
            ).fetchall()
        else:
            cand_rows = conn.execute(
                """
                SELECT id, phage_sample_id, phage_name, host_strain_id, host_name, host_species
                FROM phage_host_assays
                WHERE source_connector_id = ?
                """,
                (connector_id,),
            ).fetchall()

        clean_sheet = str(sheet_id or "").strip()
        is_full_scope = not clean_sheet or clean_sheet in {ALL_MATCHING_SHEETS_ID, "配型明细"}
        if is_full_scope:
            return [str(r["id"]) for r in cand_rows if str(r["id"]) not in seen_assay_ids]

        from .matching_sheet_sync import (
            _fetch_records_and_panels_lookup,
            _load_genus_classification_index,
            _resolve_record_info,
            format_species_sheet_names,
            resolve_assay_genus_group,
        )

        rec_map, token_map, _panel_map = _fetch_records_and_panels_lookup(self.db_path)
        genus_index = _load_genus_classification_index(self.db_path)
        missing: List[str] = []
        for row in cand_rows:
            aid = str(row["id"])
            if aid in seen_assay_ids:
                continue
            p_rec = _resolve_record_info(str(row["phage_sample_id"] or "").strip(), row["phage_name"], rec_map, token_map)
            h_rec = _resolve_record_info(str(row["host_strain_id"] or "").strip(), row["host_name"], rec_map, token_map)
            _code, _label, prefix = resolve_assay_genus_group(dict(row), p_rec, h_rec, genus_index)
            d_title, _m_title = format_species_sheet_names(prefix)
            if d_title == clean_sheet:
                missing.append(aid)
        return missing

    def _apply_matching_assays(
        self,
        conn: sqlite3.Connection,
        diff_items: List[Tuple[str, Optional[str], Dict[str, Any]]],
        strategy: str,
        connector_id: str,
        panel_id: Optional[str],
        now: str,
        *,
        sheet_id: Optional[str] = None,
        changed_ids: Optional[set[str]] = None,
        skip_unchanged_rows: bool = False,
        mark_missing_for_connector: bool = False,
        delete_missing_mode: str = "prune_unreferenced",
        extra_out: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, int, int, int, int, bool]:
        sample_lookup, species_by_id = self._lookup_sample_ids_and_species(conn)
        panel_lookup: Dict[str, str] = {}
        for p_row in conn.execute("SELECT id, name FROM matching_panels").fetchall():
            if p_row["name"]:
                panel_lookup[str(p_row["name"]).strip()] = str(p_row["id"])

        inserted = updated = conflict = skipped = 0
        preserved_local_assays = 0
        conflict_details: List[Dict[str, Any]] = []
        seen_assay_ids: set[str] = set()
        affected_pairs: List[Tuple[str, str]] = []

        for status, matched_id, row in diff_items:
            phage_code = str(row.get("phage_code") or "").strip()
            phage_name = str(row["phage_name"]).strip()
            host_code = str(row.get("host_code") or "").strip()
            host_name = str(row["host_name"]).strip()
            phage_sample_id = (
                sample_lookup.get(phage_code.lower())
                or sample_lookup.get(phage_name.lower())
                or phage_name
            )
            host_strain_id = (
                sample_lookup.get(host_code.lower())
                or sample_lookup.get(host_name.lower())
            )
            resolved_species = row.get("host_species") or (species_by_id.get(host_strain_id) if host_strain_id else None)
            effective_panel_id = panel_id or panel_lookup.get(str(row.get("panel_name") or "").strip())

            if status == "conflict":
                if matched_id:
                    seen_assay_ids.add(matched_id)
                if strategy == "keep_local":
                    conflict += 1
                    skipped += 1
                    continue
                if strategy in {"overwrite_remote", "safe_merge"} and matched_id:
                    if skip_unchanged_rows and changed_ids is not None and matched_id not in changed_ids:
                        if strategy == "safe_merge":
                            conn.execute(
                                "UPDATE phage_host_assays SET synced_at = ? WHERE id = ? AND synced_at IS NULL",
                                (now, matched_id),
                            )
                        skipped += 1
                        continue
                    # 板录入的测定（plate_id 非空）只同步读数，不改变其来源与板/点位溯源，
                    # 否则该行会被当作连接器数据，后续远端删除时可能被误清理。
                    plate_row = conn.execute(
                        """
                        SELECT plate_id, condition_json, phage_sample_id, host_name,
                               cloud_sync_id, external_row_key, spot_grade, lysis_score,
                               synced_at, updated_at
                        FROM phage_host_assays WHERE id = ?
                        """,
                        (matched_id,),
                    ).fetchone()
                    if strategy == "safe_merge" and plate_row is not None and is_local_assay_dirty(plate_row):
                        conflict += 1
                        preserved_local_assays += 1
                        skipped += 1
                        if len(conflict_details) < 50:
                            conflict_details.append(
                                {
                                    "phage_name": phage_name,
                                    "host_name": host_name,
                                    "local_grade": str(plate_row["spot_grade"] or ""),
                                    "local_score": plate_row["lysis_score"],
                                    "remote_grade": str(row.get("spot_grade") or ""),
                                    "remote_score": row.get("lysis_score"),
                                    "reason": "local_unsynced_assay",
                                }
                            )
                        continue
                    is_plate_linked = bool(plate_row and plate_row["plate_id"])
                    merged_cond_json = _merge_assay_condition_json(
                        plate_row["condition_json"] if plate_row else None,
                        row.get("condition_patch"),
                    )
                    if plate_row and not str(plate_row["cloud_sync_id"] or "").strip():
                        from src.backend.services.cloud_db import row_mapper

                        prev_ext = str(plate_row["external_row_key"] or "").strip()
                        anchor_id = row_mapper.make_assay_id(prev_ext) if prev_ext else str(matched_id)
                        conn.execute(
                            "UPDATE phage_host_assays SET cloud_sync_id = ? WHERE id = ? AND (cloud_sync_id IS NULL OR TRIM(cloud_sync_id) = '')",
                            (anchor_id, matched_id),
                        )
                    if row.get("_from_matrix"):
                        conn.execute(
                            """
                            UPDATE phage_host_assays
                            SET phage_sample_id = COALESCE(NULLIF(?, ''), phage_sample_id),
                                host_strain_id = COALESCE(?, host_strain_id),
                                host_species = COALESCE(NULLIF(?, ''), host_species),
                                spot_grade = ?, lysis_score = ?, eop = COALESCE(?, eop),
                                condition_json = ?, synced_at = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                phage_sample_id,
                                host_strain_id,
                                resolved_species,
                                row["spot_grade"],
                                row["lysis_score"],
                                row["eop"],
                                merged_cond_json,
                                now,
                                now,
                                matched_id,
                            ),
                        )
                        self._record_sync_assay_upsert(conn, matched_id, plate_row, affected_pairs)
                        updated += 1
                        continue
                    if is_plate_linked:
                        conn.execute(
                            """
                            UPDATE phage_host_assays
                            SET phage_sample_id = ?, phage_name = ?,
                                host_strain_id = COALESCE(?, host_strain_id),
                                host_name = ?, host_species = ?, assay_type = ?, lysis_score = ?, eop = ?,
                                spot_grade = ?, plaque_diameter_mm = ?, halo_diameter_mm = ?,
                                moi = ?, replicate_index = ?, assay_date = ?, operator = ?, notes = ?,
                                condition_json = ?, synced_at = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                phage_sample_id,
                                phage_name,
                                host_strain_id,
                                host_name,
                                resolved_species,
                                row["assay_type"],
                                row["lysis_score"],
                                row["eop"],
                                row["spot_grade"],
                                row["plaque_diameter_mm"],
                                row["halo_diameter_mm"],
                                row["moi"],
                                int(row.get("replicate_index") or 1),
                                row["assay_date"],
                                row["operator"],
                                row["notes"],
                                merged_cond_json,
                                now,
                                now,
                                matched_id,
                            ),
                        )
                        self._record_sync_assay_upsert(conn, matched_id, plate_row, affected_pairs)
                        updated += 1
                        continue
                    conn.execute(
                        """
                        UPDATE phage_host_assays
                        SET phage_sample_id = ?, phage_name = ?,
                            host_strain_id = COALESCE(?, host_strain_id),
                            host_name = ?, host_species = ?, assay_type = ?, lysis_score = ?, eop = ?,
                            spot_grade = ?, plaque_diameter_mm = ?, halo_diameter_mm = ?,
                            moi = ?, replicate_index = ?, assay_date = ?, operator = ?, notes = ?,
                            condition_json = ?,
                            source_type = 'connector', source_connector_id = ?,
                            external_row_key = ?, synced_at = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            phage_sample_id,
                            phage_name,
                            host_strain_id,
                            host_name,
                            resolved_species,
                            row["assay_type"],
                            row["lysis_score"],
                            row["eop"],
                            row["spot_grade"],
                            row["plaque_diameter_mm"],
                            row["halo_diameter_mm"],
                            row["moi"],
                            int(row.get("replicate_index") or 1),
                            row["assay_date"],
                            row["operator"],
                            row["notes"],
                            merged_cond_json,
                            connector_id,
                            row["external_row_key"],
                            now,
                            now,
                            matched_id,
                        ),
                    )
                    self._record_sync_assay_upsert(conn, matched_id, plate_row, affected_pairs)
                    updated += 1
                    continue

            if status == "skip":
                skipped += 1
                continue

            assay_id = f"assay_{uuid.uuid4().hex[:12]}"
            seen_assay_ids.add(assay_id)
            ext_key = row["external_row_key"]
            if status == "conflict" and strategy == "append_only":
                ext_key = f"{ext_key}::append::{assay_id[-6:]}"

            initial_cond_json = _merge_assay_condition_json(None, row.get("condition_patch"))
            effective_assay_date = row.get("assay_date")
            if row.get("_from_matrix") and not effective_assay_date:
                effective_assay_date = now[:10]
            from src.backend.services.cloud_db import row_mapper, write_hooks

            cloud_sync_id_val = row_mapper.make_assay_id(str(ext_key)) if ext_key else assay_id
            conn.execute(
                """
                INSERT INTO phage_host_assays (
                    id, phage_sample_id, host_strain_id, host_name, host_species,
                    assay_type, lysis_score, eop, spot_grade, plaque_diameter_mm,
                    halo_diameter_mm, moi, replicate_index, assay_date, operator, notes,
                    condition_json, panel_id, phage_name, source_type, source_connector_id,
                    external_row_key, cloud_sync_id, synced_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assay_id,
                    phage_sample_id,
                    host_strain_id,
                    host_name,
                    resolved_species,
                    row["assay_type"],
                    row["lysis_score"],
                    row["eop"],
                    row["spot_grade"],
                    row["plaque_diameter_mm"],
                    row["halo_diameter_mm"],
                    row["moi"],
                    int(row.get("replicate_index") or 1),
                    effective_assay_date,
                    row["operator"],
                    row["notes"],
                    initial_cond_json,
                    effective_panel_id,
                    phage_name,
                    "connector",
                    connector_id,
                    ext_key,
                    cloud_sync_id_val,
                    now,
                    now,
                    now,
                ),
            )
            inserted_row = conn.execute(
                "SELECT * FROM phage_host_assays WHERE id = ?", (assay_id,)
            ).fetchone()
            if inserted_row is not None:
                write_hooks.record_assay_upsert_in_tx(conn, dict(inserted_row))
            affected_pairs.append((phage_sample_id, host_name))
            inserted += 1

        deleted_count = 0
        guard_triggered = False
        if mark_missing_for_connector and delete_missing_mode != "mark_only":
            deleted_count, guard_triggered = self._prune_scoped_missing_assays(
                conn,
                connector_id=connector_id,
                panel_id=panel_id,
                sheet_id=sheet_id,
                seen_assay_ids=seen_assay_ids,
                diff_item_count=len(diff_items),
                affected_pairs=affected_pairs,
            )

        if affected_pairs:
            from src.backend.services.biobank.matching_store import MatchingStore

            MatchingStore._refresh_profiles_for_pairs_in_tx(conn, affected_pairs)

        if extra_out is not None:
            extra_out["preserved_local_count"] = preserved_local_assays
            extra_out["conflict_details"] = conflict_details

        return inserted, updated, conflict, skipped, deleted_count, guard_triggered

    @staticmethod
    def _record_sync_assay_upsert(
        conn: sqlite3.Connection,
        assay_id: str,
        prev_row: Optional[sqlite3.Row],
        affected_pairs: List[Tuple[str, str]],
    ) -> None:
        updated_row = conn.execute(
            "SELECT * FROM phage_host_assays WHERE id = ?",
            (assay_id,),
        ).fetchone()
        if updated_row is None:
            return
        from src.backend.services.cloud_db import write_hooks

        write_hooks.record_assay_upsert_in_tx(conn, dict(updated_row))
        if prev_row is not None:
            affected_pairs.append((str(prev_row["phage_sample_id"] or ""), str(prev_row["host_name"] or "")))
        affected_pairs.append((str(updated_row["phage_sample_id"] or ""), str(updated_row["host_name"] or "")))

    def _prune_scoped_missing_assays(
        self,
        conn: sqlite3.Connection,
        *,
        connector_id: str,
        panel_id: Optional[str],
        sheet_id: Optional[str],
        seen_assay_ids: set[str],
        diff_item_count: int,
        affected_pairs: List[Tuple[str, str]],
    ) -> Tuple[int, bool]:
        missing_ids = self._collect_scoped_missing_assay_ids(
            conn,
            connector_id=connector_id,
            panel_id=panel_id,
            sheet_id=sheet_id,
            seen_assay_ids=seen_assay_ids,
        )
        if not missing_ids:
            return 0, False
        if diff_item_count == 0:
            return 0, True
        placeholders = ",".join("?" for _ in missing_ids)
        old_assays = conn.execute(
            f"""
            SELECT a.id, a.phage_sample_id, a.host_name, a.external_row_key, a.cloud_sync_id,
                   COALESCE(c.od_curve_json, a.od_curve_json) AS effective_od_curve_json
            FROM phage_host_assays a
            LEFT JOIN phage_assay_curves c ON c.assay_id = a.id
            WHERE a.id IN ({placeholders})
            """,
            missing_ids,
        ).fetchall()
        conn.executemany(
            "DELETE FROM phage_assay_curves WHERE assay_id = ?",
            [(aid,) for aid in missing_ids],
        )
        conn.executemany(
            "DELETE FROM phage_host_assays WHERE id = ?",
            [(aid,) for aid in missing_ids],
        )
        if old_assays:
            from src.backend.services.cloud_db import write_hooks

            for old_a in old_assays:
                affected_pairs.append((str(old_a["phage_sample_id"] or ""), str(old_a["host_name"] or "")))
                write_hooks.record_assay_delete_in_tx(
                    conn,
                    str(old_a["id"]),
                    old_a["external_row_key"],
                    cloud_sync_id=old_a["cloud_sync_id"],
                    has_od_curve=bool(str(old_a["effective_od_curve_json"] or "").strip()),
                )
        return len(missing_ids), False

    def _write_snapshot(
        self,
        connector_id: str,
        run_id: str,
        dataset: TabularDataset,
        normalized: List[Dict[str, Any]],
        summary: Dict[str, Any],
    ) -> str:
        conn_dir = (self.snapshots_dir / connector_id).resolve()
        conn_dir.relative_to(self.snapshots_dir.resolve())
        conn_dir.mkdir(parents=True, exist_ok=True)
        snap_path = (conn_dir / f"{run_id}.json").resolve()
        snap_path.relative_to(conn_dir)

        payload = {
            "run_id": run_id,
            "connector_id": connector_id,
            "dataset": dataset.model_dump(),
            "normalized_rows": normalized,
            "summary": summary,
        }
        with open(snap_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        try:
            return str(snap_path.relative_to(_PROJECT_ROOT))
        except ValueError:
            return str(snap_path)

    def commit_sync(
        self,
        connector_id: str,
        *,
        sheet_id: Optional[str] = None,
        target_type: Optional[str] = None,
        layout_mode: str = "long_table",
        mapping: Optional[Dict[str, Any]] = None,
        conflict_strategy: str = "overwrite_remote",
        panel_id: Optional[str] = None,
        raw_text: Optional[str] = None,
        force_refresh: bool = False,
        skip_unchanged_rows: bool = False,
        delete_missing_mode: str = "prune_unreferenced",
        preloaded: Optional[Tuple[TabularDataset, str, List[Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """执行数据同步：落盘快照、按策略写入 SQLite 并记录审计表 `biobank_sync_runs`。"""
        if conflict_strategy not in {"safe_merge", "keep_local", "overwrite_remote", "append_only"}:
            raise ValueError(f"不支持的冲突策略: {conflict_strategy}")
        if delete_missing_mode not in {"prune_unreferenced", "mark_only", "force_delete"}:
            raise ValueError(f"不支持的远端删除同步策略: {delete_missing_mode}")

        run_id = f"run_{uuid.uuid4().hex[:12]}"
        started_at = datetime.now(timezone.utc).isoformat()
        resolved_target = target_type or "matching_assays"
        if preloaded is not None:
            self.get_connector(connector_id)
            dataset, resolved_target, normalized, clean_stats = preloaded
        else:
            _rec, dataset, resolved_target, normalized, clean_stats = self._fetch_and_normalize_detailed(
                connector_id,
                sheet_id=sheet_id,
                target_type=target_type,
                layout_mode=layout_mode,
                mapping=mapping,
                panel_id=panel_id,
                raw_text=raw_text,
                force_refresh=force_refresh,
            )

        conn = self._connect()
        try:
            now = datetime.now().isoformat()
            missing_marked = 0
            pruned_empty = 0
            deleted_count = 0
            protected_missing_codes: List[str] = []
            deletion_guard_triggered = False
            touched_cloud_targets: set[str] = set()
            merge_extra: Dict[str, Any] = {}
            if resolved_target == "strain_records":
                diff_items, diff_counts, changed_ids, existing_meta = self._classify_strain_diff_detailed(
                    conn, normalized
                )
                (
                    inserted,
                    updated,
                    conflict,
                    skipped,
                    missing_marked,
                    pruned_empty,
                    deleted_count,
                    protected_missing_codes,
                    deletion_guard_triggered,
                ) = self._apply_strain_records(
                    conn,
                    diff_items,
                    conflict_strategy,
                    now,
                    connector_id=connector_id,
                    sheet_id=sheet_id,
                    changed_ids=changed_ids,
                    existing_meta_by_id=existing_meta,
                    skip_unchanged_rows=skip_unchanged_rows,
                    mark_missing_for_connector=True,
                    delete_missing_mode=delete_missing_mode,
                    touched_cloud_targets=touched_cloud_targets,
                    extra_out=merge_extra,
                )
                if deleted_count > 0 or pruned_empty > 0:
                    freezers_rows = load_freezers_rows(conn)
                    if freezers_rows:
                        reconcile_res = reconcile_freezer_occupancy(conn, freezers_rows)
                        if reconcile_res.get("cleared"):
                            touched_cloud_targets.update(("bacterial", "viral"))
            else:
                is_matrix_pull = clean_stats.get("layout_detected") == "matrix_workbook"
                diff_items, diff_counts, changed_assay_ids = self._classify_assay_diff_detailed(
                    conn, normalized, panel_id
                )
                (
                    inserted,
                    updated,
                    conflict,
                    skipped,
                    deleted_count,
                    deletion_guard_triggered,
                ) = self._apply_matching_assays(
                    conn,
                    diff_items,
                    conflict_strategy,
                    connector_id,
                    panel_id,
                    now,
                    sheet_id=sheet_id,
                    changed_ids=changed_assay_ids,
                    skip_unchanged_rows=skip_unchanged_rows,
                    mark_missing_for_connector=not is_matrix_pull,
                    delete_missing_mode=delete_missing_mode,
                    extra_out=merge_extra,
                )
                if panel_id:
                    conn.execute(
                        "UPDATE matching_panels SET last_synced_at = ?, updated_at = ? WHERE id = ?",
                        (now, now, panel_id),
                    )

            finished_at = datetime.now(timezone.utc).isoformat()
            fingerprint = compute_normalized_fingerprint(normalized, target_type=resolved_target)
            preserved_local_count = int(merge_extra.get("preserved_local_count") or 0)
            conflict_details = list(merge_extra.get("conflict_details") or [])
            summary = {
                "strategy": conflict_strategy,
                "delete_missing_mode": delete_missing_mode,
                "diff_counts": diff_counts,
                "cleaned_stats": clean_stats,
                "fingerprint": fingerprint,
                "inserted_count": inserted,
                "updated_count": updated,
                "conflict_count": conflict,
                "skipped_count": skipped,
                "deleted_count": deleted_count,
                "missing_marked_count": missing_marked,
                "pruned_empty_count": pruned_empty,
                "protected_missing_codes": protected_missing_codes,
                "deletion_guard_triggered": deletion_guard_triggered,
                "preserved_local_count": preserved_local_count,
                "conflict_details": conflict_details,
            }
            snap_rel_path = self._write_snapshot(connector_id, run_id, dataset, normalized, summary)

            conn.execute(
                """
                INSERT INTO biobank_sync_runs (
                    id, connector_id, target_type, panel_id, status,
                    total_rows, inserted_count, updated_count, conflict_count, skipped_count,
                    snapshot_rel_path, diff_summary_json, error_message, started_at, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    connector_id,
                    resolved_target,
                    panel_id,
                    "completed",
                    len(normalized),
                    inserted,
                    updated,
                    conflict,
                    skipped,
                    snap_rel_path,
                    json.dumps(summary, ensure_ascii=False),
                    None,
                    started_at,
                    finished_at,
                ),
            )
            should_preserve_fp = conflict_strategy in {"keep_local", "safe_merge"} and conflict > 0
            if should_preserve_fp:
                change_status = "conflict" if conflict_strategy == "safe_merge" else "synced"
                conn.execute(
                    """
                    UPDATE biobank_connectors
                    SET last_sync_status = 'completed', last_sync_at = ?, last_error = NULL,
                        last_checked_at = ?, last_change_status = ?,
                        last_changed_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (finished_at, finished_at, change_status, finished_at, now, connector_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE biobank_connectors
                    SET last_sync_status = 'completed', last_sync_at = ?, last_error = NULL,
                        last_checked_at = ?, last_fingerprint = ?, last_change_status = 'synced',
                        last_changed_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (finished_at, finished_at, fingerprint, finished_at, now, connector_id),
                )
            conn.commit()
            if resolved_target != "strain_records" and (inserted > 0 or updated > 0 or deleted_count > 0):
                touched_cloud_targets.add("viral")
            if touched_cloud_targets:
                from src.backend.services.cloud_db import write_hooks

                write_hooks.emit_after_commit(sorted(touched_cloud_targets))
            return self.get_sync_run(run_id)
        except Exception as exc:
            finished_at = datetime.now(timezone.utc).isoformat()
            now = datetime.now().isoformat()
            conn.rollback()
            conn.execute(
                """
                INSERT INTO biobank_sync_runs (
                    id, connector_id, target_type, panel_id, status,
                    total_rows, inserted_count, updated_count, conflict_count, skipped_count,
                    error_message, started_at, finished_at
                )
                VALUES (?, ?, ?, ?, 'failed', 0, 0, 0, 0, 0, ?, ?, ?)
                """,
                (run_id, connector_id, resolved_target, panel_id, str(exc), started_at, finished_at),
            )
            conn.execute(
                """
                UPDATE biobank_connectors
                SET last_sync_status = 'failed', last_sync_at = ?, last_error = ?,
                    last_checked_at = ?, last_change_status = 'error', updated_at = ?
                WHERE id = ?
                """,
                (finished_at, str(exc), finished_at, now, connector_id),
            )
            conn.commit()
            logger.error("Biobank sync 失败 (connector=%s, run=%s): %s", connector_id, run_id, exc)
            raise
        finally:
            conn.close()

    def _row_to_sync_run(self, row: sqlite3.Row) -> Dict[str, Any]:
        raw_diff = row["diff_summary_json"]
        diff_summary = json.loads(raw_diff) if raw_diff else None
        summary_dict = diff_summary if isinstance(diff_summary, dict) else {}
        return {
            "id": row["id"],
            "connector_id": row["connector_id"],
            "target_type": row["target_type"],
            "panel_id": row["panel_id"],
            "status": row["status"],
            "total_rows": row["total_rows"],
            "inserted_count": row["inserted_count"],
            "updated_count": row["updated_count"],
            "conflict_count": row["conflict_count"],
            "skipped_count": row["skipped_count"],
            "deleted_count": int(summary_dict.get("deleted_count") or 0),
            "missing_marked_count": int(summary_dict.get("missing_marked_count") or 0),
            "pruned_empty_count": int(summary_dict.get("pruned_empty_count") or 0),
            "protected_missing_codes": list(summary_dict.get("protected_missing_codes") or []),
            "deletion_guard_triggered": bool(summary_dict.get("deletion_guard_triggered")),
            "preserved_local_count": int(summary_dict.get("preserved_local_count") or 0),
            "conflict_details": list(summary_dict.get("conflict_details") or []),
            "snapshot_rel_path": row["snapshot_rel_path"],
            "diff_summary": diff_summary,
            "error_message": row["error_message"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    def get_sync_run(self, run_id: str) -> Dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM biobank_sync_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(f"同步记录不存在: {run_id}")
            return self._row_to_sync_run(row)
        finally:
            conn.close()

    def list_sync_runs(self, connector_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            if connector_id:
                rows = conn.execute(
                    "SELECT * FROM biobank_sync_runs WHERE connector_id = ? ORDER BY started_at DESC LIMIT ?",
                    (connector_id, max(1, limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM biobank_sync_runs ORDER BY started_at DESC LIMIT ?",
                    (max(1, limit),),
                ).fetchall()
            return [self._row_to_sync_run(r) for r in rows]
        finally:
            conn.close()

    def get_sync_run_snapshot(self, run_id: str) -> Optional[Dict[str, Any]]:
        run = self.get_sync_run(run_id)
        rel = run.get("snapshot_rel_path")
        if not rel:
            return None
        cand = Path(rel)
        if not cand.is_absolute():
            cand = (_PROJECT_ROOT / cand).resolve()
        else:
            cand = cand.resolve()
        if not cand.is_file():
            fallback = (self.snapshots_dir / run["connector_id"] / f"{run_id}.json").resolve()
            if not fallback.is_file():
                return None
            cand = fallback
        return json.loads(cand.read_text(encoding="utf-8"))

    def _resolve_snapshot_path(self, snapshot_rel_path: Optional[str]) -> Optional[Path]:
        if not snapshot_rel_path or not str(snapshot_rel_path).strip():
            return None
        raw_path = Path(str(snapshot_rel_path).strip())
        snapshots_root = self.snapshots_dir.resolve()
        project_root = _PROJECT_ROOT.resolve()
        default_parts = Path("storage", "biobank", "snapshots").parts

        if raw_path.is_absolute():
            resolved = raw_path.resolve()
        elif raw_path.parts[: len(default_parts)] == default_parts:
            resolved = (project_root / raw_path).resolve()
        else:
            proj_cand = (project_root / raw_path).resolve()
            resolved = proj_cand if proj_cand.is_relative_to(snapshots_root) else (snapshots_root / raw_path).resolve()

        if not resolved.is_relative_to(snapshots_root):
            logger.warning(
                "拦截到越界快照路径操作: raw=%s resolved=%s root=%s",
                snapshot_rel_path,
                resolved,
                snapshots_root,
            )
            raise ValueError(f"非法快照路径，禁止访问快照目录之外的文件: {snapshot_rel_path}")
        return resolved

    def _safe_remove_snapshot_file(self, snapshot_rel_path: Optional[str]) -> bool:
        target = self._resolve_snapshot_path(snapshot_rel_path)
        if target is None:
            return False
        if target.is_file():
            target.unlink()
            return True
        return False

    def delete_sync_run(self, run_id: str) -> Dict[str, Any]:
        """删除单条同步记录及其关联本地快照文件。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, snapshot_rel_path FROM biobank_sync_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"同步记录不存在: {run_id}")
            removed = self._safe_remove_snapshot_file(row["snapshot_rel_path"])
            conn.execute("DELETE FROM biobank_sync_runs WHERE id = ?", (run_id,))
            conn.commit()
            return {
                "run_id": run_id,
                "deleted_runs": 1,
                "deleted_files": 1 if removed else 0,
            }
        finally:
            conn.close()

    def prune_sync_runs(
        self,
        keep_latest: int = 0,
        connector_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """按时间倒序保留最近 N 条同步记录，其余清理本地快照并删库。"""
        if keep_latest < 0:
            raise ValueError("keep_latest 不能小于 0")
        conn = self._connect()
        try:
            if connector_id:
                rows = conn.execute(
                    "SELECT id, snapshot_rel_path FROM biobank_sync_runs "
                    "WHERE connector_id = ? ORDER BY started_at DESC, rowid DESC",
                    (connector_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, snapshot_rel_path FROM biobank_sync_runs "
                    "ORDER BY started_at DESC, rowid DESC"
                ).fetchall()

            kept_rows = rows[:keep_latest]
            prune_rows = rows[keep_latest:]
            for row in prune_rows:
                self._resolve_snapshot_path(row["snapshot_rel_path"])

            deleted_files = 0
            for row in prune_rows:
                if self._safe_remove_snapshot_file(row["snapshot_rel_path"]):
                    deleted_files += 1

            prune_ids = [str(row["id"]) for row in prune_rows]
            for start in range(0, len(prune_ids), 500):
                batch = prune_ids[start : start + 500]
                placeholders = ",".join("?" for _ in batch)
                conn.execute(
                    f"DELETE FROM biobank_sync_runs WHERE id IN ({placeholders})",
                    batch,
                )
            conn.commit()
            return {
                "deleted_runs": len(prune_rows),
                "deleted_files": deleted_files,
                "kept_runs": len(kept_rows),
                "keep_latest": keep_latest,
            }
        finally:
            conn.close()
