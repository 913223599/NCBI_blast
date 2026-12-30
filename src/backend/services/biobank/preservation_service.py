# -*- coding: utf-8 -*-
"""
Biobank 新规则菌毒种批量保藏编排服务 (PreservationService)。

职责：
- 维护实验室属码规则与实时统计（库存、盒数、中间空缺流水号、下一分配号/盒位）；
- 算号预检（优先拉取最新在线表 -> 空缺优先/顺延分配编号与 3 连管盒位 -> 未规划属默认杂菌并推荐新属码）；
- 本地原子落盘（records + sequences 16S 关联 + preservation_batches 审计单 + 预留打印载荷）；
- 驱动远端共享文档直写、失败保留本地 + 按分表生成标准 TSV 兜底与一键重试。
"""
from __future__ import annotations

import inspect
import json
import logging
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union, cast

from src.backend.sequence_db import SequenceDBManager, get_sequence_db_manager
from src.backend.strain_db import StrainDBManager

from .connectors.tencent_docs_browser import (
    TencentDocsBrowserConnector,
    _export_cache_paths,
    _resolve_target_doc_url,
    _sanitize_profile_name,
    parse_xlsx_workbook_sheets_indexed,
)
from .connectors.url_parser import parse_online_doc_url
from .freezer_binding import (
    apply_physical_bindings_in_tx,
    commit_claim_legacy_records,
    extract_logical_box_code,
    load_freezers_rows,
    normalize_slot_label,
    parse_tube_slot_labels,
    preview_claim_legacy_records,
    reconcile_freezer_occupancy,
    resolve_physical_bindings_for_plan,
)
from .freezer_box_transfer import (
    commit_move_boxes,
    preview_move_boxes,
)
from .preservation_allocator import (
    DEFAULT_TUBE_COUNT,
    LabelPrinterAdapter,
    NoopLabelPrinterAdapter,
    allocate_slots_gap_first,
    box_code_to_index,
    build_label_print_payload,
    build_tsv_by_sheet,
    is_phage_genus_code,
    normalize_passage_value,
    normalize_tube_count,
    serial_to_box_location,
    suggest_genus_code,
    validate_preservation_items_format,
    validate_preservation_required_fields,
    validate_preservation_row_format,
)
from .remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult, TencentDocsBrowserWriter
from .schema import ensure_biobank_schema
from .strain_sheet_normalizer import (
    ALL_STRAIN_SHEETS_ID,
    _extract_origin_and_host_semantics,
    merge_strain_metadata,
)
from .sync_conflict_guard import (
    extract_strain_baseline_fields,
    read_baseline_fields_from_meta,
)
from .sync_pipeline import DEFAULT_DB_PATH, BiobankSyncPipeline

logger = logging.getLogger(__name__)

_GENUS_CODE_PATTERN = re.compile(r"^([A-Z]{4}|ZJ)$")
_LOCAL_COMMIT_LOCK = threading.RLock()
_PLAN_CACHE_LOCK = threading.Lock()
_PLAN_SHEET_CACHE: Dict[Tuple[str, int, int], Tuple[List[Tuple[Any, Any, List[int]]], List[str], Dict[str, Dict[str, int]]]] = {}
_PLAN_SHEET_CACHE_MAX = 8
_GENUS_RESOLVER_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}
_GENUS_RESOLVER_CACHE_MAX = 1024
# 历史保藏批次最多保留最近 5 条，新批次落盘后最旧批次连同明细被覆盖删除
MAX_PRESERVATION_BATCHES = 5


def _clear_preservation_plan_caches() -> None:
    """清空算号预检的进程内工作簿与属名解析缓存。"""
    with _PLAN_CACHE_LOCK:
        _PLAN_SHEET_CACHE.clear()
        _GENUS_RESOLVER_CACHE.clear()


def _resolve_local_cached_xlsx_path(connector: Optional[Dict[str, Any]]) -> Optional[Tuple[str, Path]]:
    """定位连接器对应的本地缓存 xlsx 路径，供 mtime/size 命中缓存跳过重复解压。"""
    if connector is None:
        return None
    plugin_id = str(connector.get("plugin_id") or "")
    cfg = dict(connector.get("config") or {})
    if plugin_id == "local_file_sync":
        raw_p = str(cfg.get("path") or "").strip()
        if not raw_p:
            return None
        cand = Path(raw_p).expanduser().resolve()
        if cand.is_file() and cand.suffix.lower() == ".xlsx":
            return (f"local:{cand}", cand)
        return None
    if plugin_id == "tencent_docs_browser":
        try:
            target_url = _resolve_target_doc_url(cfg)
            normalized_url = str(parse_online_doc_url(target_url)["normalized_url"])
        except Exception:
            return None
        profile_dir = TencentDocsBrowserConnector().get_profile_dir(_sanitize_profile_name(cfg.get("profile_name")))
        hashed_cache, hashed_meta = _export_cache_paths(profile_dir, normalized_url)
        if hashed_meta.is_file() and hashed_cache.is_file():
            return (f"tdoc:{normalized_url}:{hashed_cache}", hashed_cache)
        legacy_cache = profile_dir / "export_cache.xlsx"
        legacy_meta = profile_dir / "export_cache_meta.json"
        if legacy_meta.is_file() and legacy_cache.is_file():
            return (f"tdoc:{normalized_url}:{legacy_cache}", legacy_cache)
    return None


def _extract_written_row_map(
    remote_result: Optional[RemoteWriteResult],
    allowed_codes: Optional[set[str]] = None,
) -> Dict[str, int]:
    """从远端写入结果 details.written_rows 提取 sample_code -> excel_row 映射。"""
    if remote_result is None or not isinstance(remote_result.details, dict):
        return {}
    row_map: Dict[str, int] = {}
    for w in remote_result.details.get("written_rows") or []:
        if not isinstance(w, dict):
            continue
        code = str(w.get("sample_code") or "").strip().upper()
        raw_row = w.get("excel_row")
        if not code or raw_row is None:
            continue
        if allowed_codes is not None and code not in allowed_codes:
            continue
        try:
            row_num = int(raw_row)
        except (TypeError, ValueError):
            continue
        if row_num > 0:
            row_map[code] = row_num
    return row_map


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_record_meta_dict(raw_meta: Any) -> Dict[str, Any]:
    if isinstance(raw_meta, dict):
        return raw_meta
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            loaded = json.loads(raw_meta)
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError as exc:
            logger.debug("解析菌株记录 metadata JSON 失败: %s", exc)
    return {}


def _extract_delete_remote_meta(
    meta: Dict[str, Any],
    sample_code: str,
    code_genus: str,
    genus_sheet_map: Dict[str, str],
) -> Tuple[Optional[str], str, Optional[int]]:
    """从本地记录 metadata 与属码解析远端连接器 ID、目标分表名及已知行号。"""
    remote_sync = meta.get("remoteSync")
    sync_dict = remote_sync if isinstance(remote_sync, dict) else {}

    connector_id_raw = (
        sync_dict.get("connectorId")
        or sync_dict.get("connector_id")
        or meta.get("sourceConnectorId")
        or meta.get("source_connector_id")
        or meta.get("connectorId")
    )
    connector_id = str(connector_id_raw).strip() if connector_id_raw else None

    genus = str(code_genus or "").strip().upper()
    if not genus and sample_code:
        if sample_code.startswith("ZJ"):
            genus = "ZJ"
        else:
            m = _GENUS_CODE_PATTERN.match(sample_code[:4])
            if m:
                genus = m.group(1)

    sync_sheet = str(sync_dict.get("sheetId") or "").strip()
    if sync_sheet == ALL_STRAIN_SHEETS_ID:
        sync_sheet = ""
    explicit_sheet = str(meta.get("remoteSheet") or sync_sheet or "").strip()
    fallback_sheet = genus_sheet_map.get(genus) or ("杂菌" if genus == "ZJ" else genus)
    sheet_name = explicit_sheet or fallback_sheet

    raw_row = (
        meta.get("remoteExcelRow")
        if meta.get("remoteExcelRow") is not None
        else meta.get("remoteRowIndex", meta.get("remote_row_index"))
    )
    remote_row_index: Optional[int] = None
    if raw_row not in (None, ""):
        try:
            parsed = int(raw_row)
            if parsed > 0:
                remote_row_index = parsed
        except (TypeError, ValueError):
            remote_row_index = None

    return connector_id, sheet_name, remote_row_index


def _infer_items_dominant_sample_type(items: Sequence[Dict[str, Any]]) -> Optional[str]:
    for item in items:
        raw_type = str(item.get("sample_type") or "").strip().lower()
        genus_code = str(item.get("genus_code") or "").strip().upper()
        if raw_type in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(genus_code):
            return "Phage"
        if raw_type in {"bacteria", "bacteri", "细菌"} or (genus_code and not is_phage_genus_code(genus_code)):
            return "Bacteria"
    return None


def _connector_looks_like_phage(connector: Dict[str, Any]) -> bool:
    name = str(connector.get("name") or "").lower()
    return ("噬菌体" in name) or ("phage" in name)


def _extract_item_passage(item: Dict[str, Any]) -> Tuple[str, Optional[int]]:
    """提取并规范化保藏条目的传代代数，返回 `(标签文本如 'P1', 整型代数如 1)`。"""
    raw_meta = item.get("metadata")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    for cand in (
        item.get("passage"),
        item.get("passage_number"),
        item.get("passageNumber"),
        item.get("code_passage"),
        item.get("codePassage"),
        meta.get("passageNumber"),
        meta.get("passage"),
    ):
        label, num = normalize_passage_value(cand)
        if label or num is not None:
            return label, num
    return "", None


def _parse_existing_passage_from_row(meta_raw: Any, code_passage: Any = None) -> str:
    """从记录的 metadata JSON 与 code_passage 列解析有效传代代数文本，无有效值返回空串。"""
    meta_obj = _parse_record_meta_dict(meta_raw)
    for cand in (meta_obj.get("passageNumber"), meta_obj.get("passage"), code_passage):
        label, _ = normalize_passage_value(cand)
        if label:
            return label
    return ""


def _resolve_normalized_passage_map(
    passage: str,
    item_passages: Optional[Dict[str, str]],
) -> Tuple[Tuple[str, Optional[int]], Dict[str, Tuple[str, Optional[int]]]]:
    """规范化统一代数与按样本编号/ID 的精确代数映射；均为空时抛出 ValueError。"""
    default_pair = normalize_passage_value(passage)
    explicit_map: Dict[str, Tuple[str, Optional[int]]] = {}
    for raw_k, raw_v in (item_passages or {}).items():
        clean_k = str(raw_k or "").strip()
        if not clean_k:
            continue
        parsed = normalize_passage_value(raw_v)
        if parsed[0]:
            explicit_map[clean_k.upper()] = parsed
            explicit_map[clean_k] = parsed
    if not default_pair[0] and not explicit_map:
        raise ValueError("请输入有效的传代代数（如 P1）")
    return default_pair, explicit_map


def _update_record_passage_in_tx(
    conn: sqlite3.Connection,
    *,
    record_id: Optional[str],
    sample_code: str,
    passage_label: str,
    code_passage: Optional[int],
    only_missing: bool,
) -> bool:
    """在事务内将传代代数写回 records 表的 code_passage 与 metadata.passageNumber。"""
    if not passage_label:
        return False
    rec_row = None
    if record_id:
        rec_row = conn.execute(
            "SELECT id, code_passage, metadata FROM records WHERE id = ?",
            (record_id,),
        ).fetchone()
    clean_code = str(sample_code or "").strip().upper()
    if rec_row is None and clean_code:
        rec_row = conn.execute(
            "SELECT id, code_passage, metadata FROM records WHERE UPPER(sample_code) = ?",
            (clean_code,),
        ).fetchone()
    if rec_row is None:
        return False
    existing_label = _parse_existing_passage_from_row(rec_row["metadata"], rec_row["code_passage"])
    if only_missing and existing_label:
        return False
    old_full = conn.execute("SELECT * FROM records WHERE id = ?", (rec_row["id"],)).fetchone()
    old_map = {str(rec_row["id"]): dict(old_full)} if old_full is not None else {}
    meta_obj = dict(_parse_record_meta_dict(rec_row["metadata"]))
    meta_obj["passageNumber"] = passage_label
    conn.execute(
        "UPDATE records SET code_passage = ?, metadata = ? WHERE id = ?",
        (code_passage, json.dumps(meta_obj, ensure_ascii=False), rec_row["id"]),
    )
    new_full = conn.execute("SELECT * FROM records WHERE id = ?", (rec_row["id"],)).fetchone()
    if new_full is not None:
        from ..cloud_db import write_hooks

        write_hooks.record_samples_upsert_in_tx(conn, old_rows_by_id=old_map, new_rows=[dict(new_full)])
    return True


def _update_batch_item_passage_in_tx(
    conn: sqlite3.Connection,
    item_row: sqlite3.Row,
    *,
    passage_label: str,
    only_missing: bool,
    now_utc: str,
) -> bool:
    """在事务内更新保藏批次明细 preservation_batch_items.metadata_json.passageNumber。"""
    if not passage_label:
        return False
    meta_obj = dict(_parse_record_meta_dict(item_row["metadata_json"]))
    existing_label = _parse_existing_passage_from_row(meta_obj, None)
    if only_missing and existing_label:
        return False
    meta_obj["passageNumber"] = passage_label
    conn.execute(
        "UPDATE preservation_batch_items SET metadata_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(meta_obj, ensure_ascii=False), now_utc, item_row["id"]),
    )
    return True


_LABEL_INFO_FIELD_ALIASES: Dict[str, str] = {
    "passage": "passage",
    "passage_number": "passage",
    "passageNumber": "passage",
    "species_cn": "species_cn",
    "speciesCn": "species_cn",
    "name": "species_cn",
    "species_latin": "species_latin",
    "speciesLatin": "species_latin",
    "latin_name": "species_latin",
    "storage_date": "storage_date",
    "storageDate": "storage_date",
    "date": "storage_date",
    "original_code": "original_code",
    "originalCode": "original_code",
    "phage_original_code": "original_code",
    "phageOriginalCode": "original_code",
    "host": "host",
    "optimal_host_code": "host",
    "optimalHostCode": "host",
    "initial_host_code": "initial_host_code",
    "initialHostCode": "initial_host_code",
    "max_titer": "max_titer",
    "maxTiter": "max_titer",
    "storage_titer": "storage_titer",
    "storageTiter": "storage_titer",
    "titer": "storage_titer",
}


def _normalize_label_info_patch(raw_fields: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """规范化标签补填字段载荷并校验日期、传代代数格式。"""
    patch: Dict[str, Any] = {}
    for raw_k, raw_v in (raw_fields or {}).items():
        canonical = _LABEL_INFO_FIELD_ALIASES.get(str(raw_k or "").strip())
        if not canonical:
            continue
        text = "" if raw_v is None else str(raw_v).strip()
        if not text:
            continue
        if canonical == "passage":
            label, num = normalize_passage_value(text)
            if label:
                patch["passage"] = label
                patch["_code_passage"] = num
        elif canonical == "storage_date":
            try:
                datetime.strptime(text, "%Y-%m-%d")
            except ValueError as exc:
                raise ValueError(f"冻存日期格式非法 {text!r}，须为 YYYY-MM-DD") from exc
            patch["storage_date"] = text
        else:
            patch[canonical] = text
    return patch


def _resolve_label_info_patches(
    fields: Optional[Dict[str, Any]],
    item_updates: Optional[Dict[str, Dict[str, Any]]],
) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """解析统一补填字段与按样本覆盖字典，均为空时抛出 ValueError。"""
    default_patch = _normalize_label_info_patch(fields)
    explicit_map: Dict[str, Dict[str, Any]] = {}
    for raw_k, raw_patch in (item_updates or {}).items():
        clean_k = str(raw_k or "").strip()
        if not clean_k or not isinstance(raw_patch, dict):
            continue
        norm_patch = _normalize_label_info_patch(raw_patch)
        if norm_patch:
            explicit_map[clean_k.upper()] = norm_patch
            explicit_map[clean_k] = norm_patch
    if not default_patch and not explicit_map:
        raise ValueError("请至少填写一项有效的补填信息")
    return default_patch, explicit_map


def _inspect_batch_item_missing_label_fields(item_row: sqlite3.Row) -> List[str]:
    """检测单个保藏批次明细行缺失的标签打印核心字段。"""
    meta_obj = _parse_record_meta_dict(item_row["metadata_json"])
    is_phage = is_phage_genus_code(str(item_row["genus_code"] or ""))
    missing: List[str] = []
    if not _parse_existing_passage_from_row(meta_obj):
        missing.append("代数")
    if not str(item_row["species_cn"] or "").strip():
        missing.append("种名")
    if is_phage:
        orig_val = str(
            item_row["original_code"] or meta_obj.get("phageOriginalCode") or meta_obj.get("originalCode") or ""
        ).strip()
        host_val = str(
            item_row["host"] or meta_obj.get("optimalHostCode") or meta_obj.get("initialHostCode") or ""
        ).strip()
        titer_val = str(meta_obj.get("storageTiter") or meta_obj.get("maxTiter") or meta_obj.get("titer") or "").strip()
        if not orig_val:
            missing.append("原编号")
        if not host_val:
            missing.append("宿主菌")
        if not titer_val:
            missing.append("效价")
    elif not str(item_row["species_latin"] or meta_obj.get("speciesLatin") or "").strip():
        missing.append("学名")
    if not str(item_row["storage_date"] or meta_obj.get("storageDate") or "").strip():
        missing.append("日期")
    return missing


def _resolve_batch_item_field_value(item_row: sqlite3.Row, meta_obj: Dict[str, Any], key: str) -> str:
    is_phage = is_phage_genus_code(str(item_row["genus_code"] or ""))
    if key == "passage":
        return _parse_existing_passage_from_row(meta_obj)
    if key == "species_cn":
        return str(item_row["species_cn"] or "").strip()
    if key == "species_latin":
        return str(item_row["species_latin"] or meta_obj.get("speciesLatin") or "").strip()
    if key == "storage_date":
        return str(item_row["storage_date"] or meta_obj.get("storageDate") or "").strip()
    if key == "original_code":
        return str(
            item_row["original_code"]
            or (meta_obj.get("phageOriginalCode") if is_phage else "")
            or meta_obj.get("originalCode")
            or ""
        ).strip()
    if key == "host":
        return str(
            item_row["host"]
            or (meta_obj.get("optimalHostCode") or meta_obj.get("initialHostCode") or "")
        ).strip()
    if key == "initial_host_code":
        return str(meta_obj.get("initialHostCode") or "").strip()
    if key == "max_titer":
        return str(meta_obj.get("maxTiter") or "").strip()
    if key == "storage_titer":
        return str(meta_obj.get("storageTiter") or meta_obj.get("titer") or "").strip()
    return ""


def _build_combined_item_patch(
    item_row: sqlite3.Row,
    default_patch: Dict[str, Any],
    explicit_patch: Optional[Dict[str, Any]],
    *,
    only_missing: bool,
) -> Dict[str, Any]:
    """合并统一补填载荷与按行覆写载荷，避免对同快照二次更新互相覆盖。"""
    merged: Dict[str, Any] = {}
    meta_obj = _parse_record_meta_dict(item_row["metadata_json"])
    if default_patch:
        for key, val in default_patch.items():
            if key == "_code_passage":
                continue
            if only_missing and _resolve_batch_item_field_value(item_row, meta_obj, key):
                continue
            merged[key] = val
            if key == "passage":
                merged["_code_passage"] = default_patch.get("_code_passage")
    if explicit_patch:
        merged.update(explicit_patch)
    return merged


def _pick_patch_val(current_val: Any, patch: Dict[str, Any], key: str, only_missing: bool) -> Optional[str]:
    new_val = patch.get(key)
    if not isinstance(new_val, str) or not new_val:
        return None
    cur_text = str(current_val or "").strip()
    if only_missing and cur_text:
        return None
    return new_val if new_val != cur_text else None


def _apply_label_info_to_batch_item_in_tx(
    conn: sqlite3.Connection,
    item_row: sqlite3.Row,
    patch: Dict[str, Any],
    *,
    only_missing: bool,
    now_utc: str,
) -> bool:
    """在事务内把补填字段更新到 preservation_batch_items 表与 metadata_json。"""
    if not patch:
        return False
    meta_obj = dict(_parse_record_meta_dict(item_row["metadata_json"]))
    is_phage = is_phage_genus_code(str(item_row["genus_code"] or ""))
    changed = False

    species_cn = str(item_row["species_cn"] or "")
    species_latin = str(item_row["species_latin"] or "")
    storage_date = str(item_row["storage_date"] or "")
    original_code = str(item_row["original_code"] or "")
    host = str(item_row["host"] or "")

    if (val := _pick_patch_val(_parse_existing_passage_from_row(meta_obj), patch, "passage", only_missing)) is not None:
        meta_obj["passageNumber"] = val
        changed = True
    if (val := _pick_patch_val(species_cn, patch, "species_cn", only_missing)) is not None:
        species_cn = val
        meta_obj["speciesCn"] = val
        changed = True
    if (val := _pick_patch_val(species_latin or meta_obj.get("speciesLatin"), patch, "species_latin", only_missing)) is not None:
        species_latin = val
        meta_obj["speciesLatin"] = val
        changed = True
    if (val := _pick_patch_val(storage_date or meta_obj.get("storageDate"), patch, "storage_date", only_missing)) is not None:
        storage_date = val
        meta_obj["storageDate"] = val
        changed = True
    if (val := _pick_patch_val(original_code or meta_obj.get("phageOriginalCode") or meta_obj.get("originalCode"), patch, "original_code", only_missing)) is not None:
        original_code = val
        meta_obj["originalCode"] = val
        if is_phage:
            meta_obj["phageOriginalCode"] = val
        changed = True
    if (val := _pick_patch_val(host or meta_obj.get("optimalHostCode") or meta_obj.get("initialHostCode"), patch, "host", only_missing)) is not None:
        host = val
        if is_phage:
            meta_obj["optimalHostCode"] = val
        changed = True
    if is_phage and (val := _pick_patch_val(meta_obj.get("initialHostCode"), patch, "initial_host_code", only_missing)) is not None:
        meta_obj["initialHostCode"] = val
        if not host:
            host = val
        changed = True
    if (val := _pick_patch_val(meta_obj.get("maxTiter"), patch, "max_titer", only_missing)) is not None:
        meta_obj["maxTiter"] = val
        changed = True
    if (val := _pick_patch_val(meta_obj.get("storageTiter") or meta_obj.get("titer"), patch, "storage_titer", only_missing)) is not None:
        meta_obj["storageTiter"] = val
        changed = True

    if not changed:
        return False
    conn.execute(
        """
        UPDATE preservation_batch_items
        SET species_cn = ?, species_latin = ?, storage_date = ?, original_code = ?, host = ?,
            metadata_json = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            species_cn,
            species_latin,
            storage_date,
            original_code,
            host,
            json.dumps(meta_obj, ensure_ascii=False),
            now_utc,
            item_row["id"],
        ),
    )
    return True


def _apply_label_info_to_record_in_tx(
    conn: sqlite3.Connection,
    *,
    record_id: Optional[str],
    sample_code: str,
    patch: Dict[str, Any],
    only_missing: bool,
) -> bool:
    """在事务内把补填字段更新到 records 表与 metadata JSON。"""
    if not patch:
        return False
    rec_row = None
    if record_id:
        rec_row = conn.execute(
            "SELECT id, species, strain, host, collection_date, sample_type, code_genus, code_passage, metadata "
            "FROM records WHERE id = ?",
            (record_id,),
        ).fetchone()
    clean_code = str(sample_code or "").strip().upper()
    if rec_row is None and clean_code:
        rec_row = conn.execute(
            "SELECT id, species, strain, host, collection_date, sample_type, code_genus, code_passage, metadata "
            "FROM records WHERE UPPER(sample_code) = ?",
            (clean_code,),
        ).fetchone()
    if rec_row is None:
        return False

    meta_obj = dict(_parse_record_meta_dict(rec_row["metadata"]))
    is_phage = str(rec_row["sample_type"] or "").strip().lower() in {
        "phage",
        "bacteriophage",
        "噬菌体",
    } or is_phage_genus_code(str(rec_row["code_genus"] or ""))
    changed = False

    species_val = rec_row["species"]
    strain_val = rec_row["strain"]
    host_val = rec_row["host"]
    date_val = rec_row["collection_date"]
    code_passage = rec_row["code_passage"]

    if (val := _pick_patch_val(_parse_existing_passage_from_row(meta_obj, code_passage), patch, "passage", only_missing)) is not None:
        meta_obj["passageNumber"] = val
        code_passage = patch.get("_code_passage")
        changed = True
    if (val := _pick_patch_val(meta_obj.get("speciesCn") or species_val, patch, "species_cn", only_missing)) is not None:
        species_val = val
        meta_obj["speciesCn"] = val
        changed = True
    if (val := _pick_patch_val(meta_obj.get("speciesLatin"), patch, "species_latin", only_missing)) is not None:
        meta_obj["speciesLatin"] = val
        changed = True
    if (val := _pick_patch_val(date_val or meta_obj.get("storageDate"), patch, "storage_date", only_missing)) is not None:
        date_val = val
        meta_obj["storageDate"] = val
        changed = True
    if (val := _pick_patch_val(strain_val or meta_obj.get("originalCode") or meta_obj.get("phageOriginalCode"), patch, "original_code", only_missing)) is not None:
        strain_val = val
        meta_obj["originalCode"] = val
        if is_phage:
            meta_obj["phageOriginalCode"] = val
        changed = True
    if (val := _pick_patch_val(meta_obj.get("optimalHostCode") or host_val or meta_obj.get("initialHostCode"), patch, "host", only_missing)) is not None:
        host_val = val
        if is_phage:
            meta_obj["optimalHostCode"] = val
        changed = True
    if is_phage and (val := _pick_patch_val(meta_obj.get("initialHostCode"), patch, "initial_host_code", only_missing)) is not None:
        meta_obj["initialHostCode"] = val
        if not host_val:
            host_val = val
        changed = True
    if (val := _pick_patch_val(meta_obj.get("maxTiter"), patch, "max_titer", only_missing)) is not None:
        meta_obj["maxTiter"] = val
        changed = True
    if (val := _pick_patch_val(meta_obj.get("storageTiter") or meta_obj.get("titer"), patch, "storage_titer", only_missing)) is not None:
        meta_obj["storageTiter"] = val
        changed = True

    if not changed:
        return False
    old_full = conn.execute("SELECT * FROM records WHERE id = ?", (rec_row["id"],)).fetchone()
    old_map = {str(rec_row["id"]): dict(old_full)} if old_full is not None else {}
    conn.execute(
        "UPDATE records SET species = ?, strain = ?, host = ?, collection_date = ?, code_passage = ?, metadata = ? WHERE id = ?",
        (
            species_val,
            strain_val,
            host_val,
            date_val,
            code_passage,
            json.dumps(meta_obj, ensure_ascii=False),
            rec_row["id"],
        ),
    )
    new_full = conn.execute("SELECT * FROM records WHERE id = ?", (rec_row["id"],)).fetchone()
    if new_full is not None:
        from ..cloud_db import write_hooks

        write_hooks.record_samples_upsert_in_tx(conn, old_rows_by_id=old_map, new_rows=[dict(new_full)])
    return True


def _normalize_row_metadata_for_db(item: Dict[str, Any]) -> Dict[str, Any]:
    raw_extra = item.get("metadata")
    meta: Dict[str, Any] = dict(raw_extra) if isinstance(raw_extra, dict) else {}
    meta.update(
        {
            "storageDate": item.get("storage_date") or meta.get("storageDate") or "",
            "sourceFlag": item.get("source_flag") or meta.get("sourceFlag") or "-",
            "genusCode": item.get("genus_code") or meta.get("genusCode") or "",
            "sourceSheet": item.get("sheet_name") or meta.get("sourceSheet") or "",
            "rawLocation": item.get("position") or meta.get("rawLocation") or "",
            "boxCode": item.get("box_code") or meta.get("boxCode") or "",
            "slotRange": item.get("slot_range") or meta.get("slotRange") or "",
            # 是否验证/测序默认留空，仅保留显式录入值，不得因存在序列默认填“是”
            "isVerified": str(item.get("is_verified") or meta.get("isVerified") or ""),
            "isSequenced": str(item.get("is_sequenced") or meta.get("isSequenced") or ""),
        }
    )
    optional_pairs = (
        ("originalCode", "original_code"),
        ("phageOriginalCode", "phage_original_code"),
        ("initialHostCode", "initial_host_code"),
        ("optimalHostCode", "optimal_host_code"),
        ("virulenceGenes", "virulence_genes"),
        ("growthTemp", "growth_temp"),
        ("maxTiter", "max_titer"),
        ("storageTiter", "storage_titer"),
        ("optimalMedium", "optimal_medium"),
        ("lifestyle", "lifestyle"),
        ("hasDepolymeraseHalo", "has_depolymerase_halo"),
        ("isBaseFormula", "is_base_formula"),
        ("selectivePlate1", "selective_plate1"),
        ("selectivePlate2", "selective_plate2"),
        ("oxidaseTest", "oxidase_test"),
        ("catalaseTest", "catalase_test"),
        ("isAmplificationHost", "is_amplification_host"),
        ("canBeLysed", "can_be_lysed"),
        ("lyticPhageIds", "lytic_phage_ids"),
        ("commercialProductLysisTest", "commercial_product_lysis_test"),
    )
    for meta_key, src_key in optional_pairs:
        if src_key in item and item.get(src_key) is not None:
            val = str(item.get(src_key) or "").strip()
            if val:
                meta[meta_key] = val
            else:
                meta.pop(meta_key, None)
        else:
            val = str(item.get(src_key) or "").strip()
            if val:
                meta[meta_key] = val
    passage_label, _ = _extract_item_passage(item)
    if passage_label:
        meta["passageNumber"] = passage_label
    raw_slots = item.get("tube_slots")
    if isinstance(raw_slots, list) and raw_slots:
        clean_slots = [str(s).strip() for s in raw_slots if str(s).strip()]
        if clean_slots:
            meta["tubeSlots"] = clean_slots
            meta["tubeCount"] = len(clean_slots)
    elif item.get("tube_count") not in (None, ""):
        meta["tubeCount"] = normalize_tube_count(item.get("tube_count"), DEFAULT_TUBE_COUNT)
    return {k: v for k, v in meta.items() if v not in (None, "")}


def _extract_sequence_from_item(item: Dict[str, Any]) -> Tuple[str, bool]:
    """从保藏条目中提取纯序列文本，并返回是否绑定了有效序列/FASTA。"""
    raw_seq = str(item.get("sequence") or "").strip()
    raw_fasta = str(item.get("sequence_fasta") or "").strip()
    if raw_seq:
        return raw_seq, True
    if not raw_fasta:
        return "", False
    lines = [
        line.strip()
        for line in raw_fasta.splitlines()
        if line.strip() and not line.strip().startswith(">")
    ]
    return "".join(lines), True


def _derive_manual_bindings_from_items(
    raw_items: Sequence[Dict[str, Any]],
    explicit_bindings: Optional[Dict[str, Dict[str, Any]]],
) -> Optional[Dict[str, Dict[str, Any]]]:
    """若未显式传入 physical_bindings，则从预检透传的 item.physical_binding 恢复手动选择。"""
    if explicit_bindings is not None:
        return explicit_bindings
    derived: Dict[str, Dict[str, Any]] = {}
    for item in raw_items:
        pb = item.get("physical_binding")
        if not isinstance(pb, dict):
            continue
        logical_box = extract_logical_box_code(
            item.get("position"), item.get("box_id"), item.get("metadata")
        )
        if not logical_box or logical_box in derived:
            continue
        mode = str(pb.get("match_mode") or "").strip().lower()
        if mode == "logical_only":
            derived[logical_box] = {"mode": "logical_only"}
        elif mode == "manual_box":
            derived[logical_box] = {
                "mode": "box",
                "freezer_id": pb.get("freezer_id"),
                "shelf_id": pb.get("shelf_id"),
                "cabinet_id": pb.get("cabinet_id"),
                "drawer_id": pb.get("drawer_id"),
                "physical_box_id": pb.get("physical_box_id"),
                "rename_cabinet_to_genus": bool(pb.get("will_rename_cabinet")),
            }
        elif mode == "manual_rack":
            derived[logical_box] = {
                "mode": "rack",
                "freezer_id": pb.get("freezer_id"),
                "shelf_id": pb.get("shelf_id"),
                "cabinet_id": pb.get("cabinet_id"),
                "rename_cabinet_to_genus": bool(pb.get("will_rename_cabinet")),
            }
    return derived or None


def _prepare_items_for_binding(raw_items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """补齐待提交条目的逻辑 box_id、position 与自定义管数，便于精确物理匹配与打印展开。"""
    prepared: List[Dict[str, Any]] = []
    for item in raw_items:
        genus_code = str(item.get("genus_code") or "").strip().upper()
        try:
            serial_num = int(item.get("serial_number") or 0)
        except (TypeError, ValueError):
            serial_num = 0
        if not genus_code or serial_num < 1:
            label = str(item.get("species_cn") or item.get("original_code") or item.get("phage_original_code") or "待入库条目").strip()
            raise ValueError(f"{label}: 存在未归属属码或未分配编号的条目，请先在表格中选择属码分表或登记新属后再提交")
        explicit_pos = str(item.get("position") or "").strip()
        explicit_slots_raw = item.get("tube_slots")
        explicit_slots = (
            [str(s).strip() for s in explicit_slots_raw if str(s).strip()]
            if isinstance(explicit_slots_raw, list)
            else []
        )
        if not explicit_slots and explicit_pos:
            explicit_slots = parse_tube_slot_labels(explicit_pos, item.get("metadata"))
        tube_count = (
            len(explicit_slots)
            if explicit_slots
            else normalize_tube_count(item.get("tube_count"), DEFAULT_TUBE_COUNT)
        )
        slot_fallback = serial_to_box_location(genus_code, serial_num, tube_count=tube_count)
        resolved_pos = explicit_pos or str(slot_fallback["position"])
        resolved_slots = explicit_slots or list(slot_fallback["tube_slots"])
        resolved_box = str(
            item.get("box_id")
            or extract_logical_box_code(resolved_pos, None, item.get("metadata"))
            or slot_fallback["box_id"]
        )
        passage_label, _ = _extract_item_passage(item)
        entry: Dict[str, Any] = {
            **item,
            "genus_code": genus_code,
            "box_id": resolved_box,
            "position": resolved_pos,
            "tube_slots": resolved_slots,
            "tube_count": len(resolved_slots),
            "passage": passage_label,
            "custom_tube_layout": bool(item.get("custom_tube_layout")) or len(resolved_slots) != DEFAULT_TUBE_COUNT,
        }
        raw_type = str(item.get("sample_type") or "").strip().lower()
        is_phage_entry = raw_type in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(genus_code)
        if is_phage_entry:
            raw_meta = item.get("metadata")
            meta_copy: Dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}
            if "optimal_host_code" in item and item.get("optimal_host_code") is not None:
                opt_host = str(item.get("optimal_host_code") or "").strip()
            else:
                opt_host = str(meta_copy.get("optimalHostCode") or item.get("host") or "").strip()
            if "initial_host_code" in item and item.get("initial_host_code") is not None:
                init_host = str(item.get("initial_host_code") or "").strip()
            else:
                init_host = str(meta_copy.get("initialHostCode") or "").strip()
            resolved_host = opt_host or str(item.get("host") or "").strip() or init_host
            entry["optimal_host_code"] = opt_host or resolved_host
            entry["initial_host_code"] = init_host
            entry["host"] = resolved_host
            if isinstance(raw_meta, dict):
                if entry["optimal_host_code"]:
                    meta_copy["optimalHostCode"] = entry["optimal_host_code"]
                else:
                    meta_copy.pop("optimalHostCode", None)
                if init_host:
                    meta_copy["initialHostCode"] = init_host
                else:
                    meta_copy.pop("initialHostCode", None)
                entry["metadata"] = meta_copy
        prepared.append(entry)
    return prepared


_REMOTE_HEADER_TO_META: Dict[str, str] = {
    "毒力基因": "virulenceGenes",
    "最适培养温度": "growthTemp",
    "最适扩增温度": "growthTemp",
    "选择性平板1菌落特征": "selectivePlate1",
    "选择性平板2菌落特征": "selectivePlate2",
    "氧化酶实验": "oxidaseTest",
    "触媒实验": "catalaseTest",
    "是否验证": "isVerified",
    "是否测序": "isSequenced",
    "是否为扩增宿主": "isAmplificationHost",
    "原编号（其他来源需填）": "originalCode",
    "能否被裂解": "canBeLysed",
    "裂解phage编号": "lyticPhageIds",
    "市面产品裂解测试（XXX产品+可裂解/不裂解）": "commercialProductLysisTest",
    "噬菌体原始编号": "phageOriginalCode",
    "初始宿主菌编号": "initialHostCode",
    "最适宿主菌编号": "optimalHostCode",
    "最高扩增效价": "maxTiter",
    "入库效价": "storageTiter",
    "最适培养基条件": "optimalMedium",
    "生活习性": "lifestyle",
    "是否有解聚环": "hasDepolymeraseHalo",
    "是否为基础方": "isBaseFormula",
    "标识": "sourceFlag",
    "入库时间": "storageDate",
}

_REMOTE_LIFESTYLE_TO_LOCAL: Dict[str, str] = {
    "烈性": "Lytic",
    "溶原": "Temperate",
    "温和": "Temperate",
    "未知": "Unknown",
}


def _meta_text(meta: Dict[str, Any], *keys: str) -> str:
    """按候选键读取 metadata 文本，兼容历史驼峰/下划线及效价键差异。"""
    for key in keys:
        raw = meta.get(key)
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            return text
    return ""


def _merge_remote_headers_into_record(
    meta: Dict[str, Any],
    updated_fields: Dict[str, Any],
    *,
    is_phage: bool,
) -> Dict[str, str]:
    """把在线表格回读列合并进 records 标量列与 metadata，保持双向字段对称。"""
    col_updates: Dict[str, str] = {}
    origin_raw = ""
    host_raw = ""
    for hdr, val in updated_fields.items():
        text = "" if val is None else str(val).strip()
        meta_key = _REMOTE_HEADER_TO_META.get(hdr)
        if meta_key:
            meta[meta_key] = text
        if hdr == "种名":
            col_updates["species"] = text
            meta["speciesCn"] = text
        elif hdr in {"菌株来源", "毒株来源"}:
            origin_raw = text
            meta["rawOrigin"] = text
        elif hdr == "宿主样本":
            host_raw = text
            col_updates["host"] = text
            meta["hostStrain"] = text
            meta["hostSample"] = text
        elif hdr == "最适宿主菌编号":
            host_raw = host_raw or text
            col_updates["host"] = text
            meta["optimalHostCode"] = text
            meta["hostStrain"] = text
        elif hdr == "初始宿主菌编号":
            meta["initialHostCode"] = text
            if not host_raw:
                host_raw = text
            if not col_updates.get("host"):
                col_updates["host"] = text
        elif hdr == "入库时间":
            col_updates["collection_date"] = text
            meta["storageDate"] = text
        elif hdr == "保存位置":
            col_updates["position"] = text
        elif hdr == "原编号（其他来源需填）":
            col_updates["strain"] = text
            meta["originalCode"] = text
        elif hdr == "噬菌体原始编号":
            col_updates["strain"] = text
            meta["phageOriginalCode"] = text
            if not str(meta.get("originalCode") or "").strip():
                meta["originalCode"] = text
        elif hdr == "生活习性":
            meta["lifestyle"] = _REMOTE_LIFESTYLE_TO_LOCAL.get(text, text)
        elif hdr == "入库效价":
            meta["storageTiter"] = text
            meta["titer"] = text

    country_val, source_out, host_val, origin_meta = _extract_origin_and_host_semantics(
        origin_raw,
        host_raw,
        "",
        fallback_host_to_source=not is_phage,
    )
    for extra_key, extra_val in origin_meta.items():
        if extra_val:
            meta[extra_key] = extra_val
    if country_val:
        col_updates["country"] = country_val
    if origin_raw:
        # 在线表来源列原文优先保留，避免地区型文本被拆解后丢失来源内容
        col_updates["source"] = origin_raw
    elif source_out:
        col_updates["source"] = source_out
    if host_val and not col_updates.get("host"):
        col_updates["host"] = host_val
    if host_val and host_val == str(meta.get("optimalHostCode") or ""):
        meta["hostStrain"] = host_val
    return col_updates


class PreservationService:
    """新规则菌株批量保藏服务。"""

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        *,
        pipeline: Optional[BiobankSyncPipeline] = None,
        sequence_db: Optional[SequenceDBManager] = None,
        remote_writer: Optional[RemoteSheetWriter] = None,
        printer_adapter: Optional[LabelPrinterAdapter] = None,
        genus_resolver: Optional[Callable[[str, str], Dict[str, Any]]] = None,
        default_write_mode: str = "local_fallback",
    ) -> None:
        self.pipeline = pipeline or BiobankSyncPipeline(db_path=db_path or DEFAULT_DB_PATH)
        self.db_path = Path(db_path) if db_path is not None else self.pipeline.db_path
        self.sequence_db = sequence_db or get_sequence_db_manager()
        self.remote_writer = remote_writer
        self.printer_adapter = printer_adapter or NoopLabelPrinterAdapter()
        self._genus_resolver = genus_resolver
        self.default_write_mode = (
            "remote_first" if str(default_write_mode).strip() == "remote_first" else "local_fallback"
        )
        self._db_ready = False

    def _get_genus_resolver(self) -> Optional[Callable[[str, str], Dict[str, Any]]]:
        """获取延迟加载的本地词典属名解析器（离线/无词典环境安全降级）。"""
        if self._genus_resolver is not None:
            return self._genus_resolver
        try:
            from src.utils.translation.translation_data_manager import get_translation_data_manager

            mgr = get_translation_data_manager()
            resolver = getattr(mgr, "resolve_genus_names", None)
            if callable(resolver):
                def _wrapped_resolver(sp_cn: str, sp_latin: str) -> Dict[str, Any]:
                    cache_key = (str(sp_cn or "").strip(), str(sp_latin or "").strip())
                    with _PLAN_CACHE_LOCK:
                        cached = _GENUS_RESOLVER_CACHE.get(cache_key)
                    if cached is not None:
                        return cached
                    res = resolver(cache_key[0], cache_key[1])
                    norm_res = res if isinstance(res, dict) else {}
                    with _PLAN_CACHE_LOCK:
                        if len(_GENUS_RESOLVER_CACHE) >= _GENUS_RESOLVER_CACHE_MAX:
                            _GENUS_RESOLVER_CACHE.clear()
                        _GENUS_RESOLVER_CACHE[cache_key] = norm_res
                    return norm_res

                return _wrapped_resolver
        except Exception as exc:
            logger.debug("加载翻译词典属名解析器失败（已降级）: %s", exc)
        return None

    def suggest_genus_rule(
        self,
        genus_cn: str = "",
        genus_latin: str = "",
        *,
        species_cn: str = "",
        species_latin: str = "",
        category: str = "B",
    ) -> Dict[str, Any]:
        """结合本地生物医学词典与 pypinyin 推导 4 位细菌或噬菌体属码建议。"""
        rules = self.list_genus_rules_with_stats()
        existing = {str(r["genus_code"]).upper() for r in rules}
        clean_cat = "P" if str(category or "").strip().upper() == "P" else "B"
        return suggest_genus_code(
            genus_cn,
            genus_latin,
            existing_codes=existing,
            genus_resolver=self._get_genus_resolver(),
            species_cn=species_cn,
            species_latin=species_latin,
            category=clean_cat,
        )

    def _connect(self) -> sqlite3.Connection:
        if not self._db_ready:
            StrainDBManager(self.db_path).cleanup()
            self._db_ready = True
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        ensure_biobank_schema(conn.cursor())
        conn.commit()
        return conn

    def _record_preservation_changes_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        record_ids: Sequence[str] = (),
        record_codes: Sequence[str] = (),
        item_ids: Sequence[str] = (),
        batch_id: Optional[str] = None,
    ) -> List[str]:
        """为保藏批次/明细与关联记录的本地改写补写 Outbox，返回受影响目标库。"""
        from ..cloud_db import write_hooks

        targets: List[str] = []
        ids = [str(x).strip() for x in record_ids if str(x).strip()]
        codes = [str(x).strip().upper() for x in record_codes if str(x).strip()]
        if ids or codes:
            clauses: List[str] = []
            params: List[Any] = []
            if ids:
                clauses.append(f"id IN ({','.join('?' for _ in ids)})")
                params.extend(ids)
            if codes:
                clauses.append(f"UPPER(sample_code) IN ({','.join('?' for _ in codes)})")
                params.extend(codes)
            rows = conn.execute(
                f"SELECT * FROM records WHERE {' OR '.join(clauses)}",
                params,
            ).fetchall()
            new_rows = [dict(row) for row in rows]
            old_rows = {str(row["id"]): dict(row) for row in rows}
            for target in write_hooks.record_samples_upsert_in_tx(
                conn,
                old_rows_by_id=old_rows,
                new_rows=new_rows,
            ):
                if target not in targets:
                    targets.append(target)
        item_id_list = [str(x).strip() for x in item_ids if str(x).strip()]
        if item_id_list:
            item_rows = conn.execute(
                f"SELECT * FROM preservation_batch_items WHERE id IN ({','.join('?' for _ in item_id_list)})",
                item_id_list,
            ).fetchall()
            for item_row in item_rows:
                for target in write_hooks.record_preservation_batch_item_upsert_in_tx(
                    conn, dict(item_row)
                ):
                    if target not in targets:
                        targets.append(target)
        if batch_id:
            batch_row = conn.execute(
                "SELECT * FROM preservation_batches WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if batch_row is not None:
                for target in write_hooks.record_preservation_batch_upsert_in_tx(
                    conn,
                    dict(batch_row),
                    targets=targets or None,
                ):
                    if target not in targets:
                        targets.append(target)
        return targets

    def _resolve_strain_connector(
        self,
        connector_id: Optional[str],
        *,
        sample_type: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if connector_id:
            try:
                return self.pipeline.get_connector(connector_id)
            except KeyError:
                return None
        enabled_strain_conns = [
            item
            for item in self.pipeline.list_connectors()
            if item.get("enabled") and item.get("target_type") == "strain_records"
        ]
        if not enabled_strain_conns:
            return None
        clean_type = str(sample_type or "").strip().lower()
        if clean_type in {"phage", "bacteriophage", "噬菌体"}:
            phage_conn = next((c for c in enabled_strain_conns if _connector_looks_like_phage(c)), None)
            if phage_conn is not None:
                return phage_conn
        elif clean_type in {"bacteria", "bacterium", "细菌"}:
            bac_conn = next((c for c in enabled_strain_conns if not _connector_looks_like_phage(c)), None)
            if bac_conn is not None:
                return bac_conn
        return enabled_strain_conns[0]

    def _existing_serials_by_genus(self, conn: sqlite3.Connection) -> Dict[str, set[int]]:
        used: Dict[str, set[int]] = {}
        rows = conn.execute(
            "SELECT code_genus, code_serial, sample_code FROM records"
        ).fetchall()
        for rec in rows:
            genus = str(rec["code_genus"] or "").strip().upper()
            serial = rec["code_serial"]
            if (not genus or serial is None) and rec["sample_code"]:
                m = re.match(r"^([A-Z]{4}|ZJ)(\d{3,6})$", str(rec["sample_code"]).strip().upper())
                if m:
                    genus = m.group(1)
                    serial = int(m.group(2))
            if genus and serial is not None:
                used.setdefault(genus, set()).add(int(serial))
        return used

    def _existing_occupied_slots_by_genus(
        self,
        conn: sqlite3.Connection,
    ) -> Tuple[Dict[str, Dict[int, set[int]]], set[str]]:
        """从本地 records 提取各属每盒真实已占孔位集合，以及存在非标准 3 孔布局的属集合。"""
        occupied: Dict[str, Dict[int, set[int]]] = {}
        nonstandard: set[str] = set()
        rows = conn.execute(
            "SELECT code_genus, code_serial, sample_code, box_id, position, metadata FROM records"
        ).fetchall()
        for rec in rows:
            genus = str(rec["code_genus"] or "").strip().upper()
            serial = rec["code_serial"]
            if (not genus or serial is None) and rec["sample_code"]:
                m = re.match(r"^([A-Z]{4}|ZJ)(\d{3,6})$", str(rec["sample_code"]).strip().upper())
                if m:
                    genus = m.group(1)
                    serial = int(m.group(2))
            if not genus:
                continue
            meta_obj = _parse_record_meta_dict(rec["metadata"])
            pos_txt = str(rec["position"] or "").strip()
            box_txt = str(rec["box_id"] or "").strip()
            slots = parse_tube_slot_labels(pos_txt, meta_obj)
            if slots:
                logical_box = extract_logical_box_code(pos_txt, box_txt, meta_obj)
                box_suffix = logical_box.split("-")[-1] if "-" in logical_box else logical_box
                b_idx = box_code_to_index(box_suffix)
                s_nums = [int(s) for s in slots if str(s).isdigit()]
                if s_nums:
                    occupied.setdefault(genus, {}).setdefault(b_idx, set()).update(s_nums)
                    if len(s_nums) != DEFAULT_TUBE_COUNT or (
                        serial is not None
                        and serial_to_box_location(genus, int(serial))["position"] != pos_txt.upper()
                    ):
                        nonstandard.add(genus)
                    continue
            if serial is not None:
                std = serial_to_box_location(genus, int(serial))
                b_idx = box_code_to_index(std["box_code"])
                s_nums = [int(s) for s in std["tube_slots"] if str(s).isdigit()]
                occupied.setdefault(genus, {}).setdefault(b_idx, set()).update(s_nums)
        return occupied, nonstandard

    def list_genus_rules_with_stats(self) -> List[Dict[str, Any]]:
        """返回所有属码规则及对应的库存数量、盒数、中间空缺号和下一个建议编号/位置。"""
        conn = self._connect()
        try:
            rule_rows = conn.execute(
                """
                SELECT genus_code, genus_cn, genus_latin, sheet_name, is_builtin, notes, created_at, updated_at
                FROM biobank_genus_rules
                ORDER BY is_builtin DESC, genus_code ASC
                """
            ).fetchall()
            used_map = self._existing_serials_by_genus(conn)
            box_sets: Dict[str, set[str]] = {}
            for rec in conn.execute("SELECT code_genus, box_id FROM records WHERE code_genus IS NOT NULL").fetchall():
                g = str(rec["code_genus"] or "").strip().upper()
                b = str(rec["box_id"] or "").strip()
                if g and b:
                    box_sets.setdefault(g, set()).add(b)
        finally:
            conn.close()

        results: List[Dict[str, Any]] = []
        for row in rule_rows:
            code = str(row["genus_code"]).strip().upper()
            serials = used_map.get(code, set())
            max_serial = max(serials) if serials else 0
            gaps = [num for num in range(1, max_serial + 1) if num not in serials]
            next_serial = gaps[0] if gaps else (max_serial + 1)
            next_slot = serial_to_box_location(code, next_serial)
            is_phage_rule = is_phage_genus_code(code)
            results.append(
                {
                    "genus_code": code,
                    "genus_cn": row["genus_cn"],
                    "genus_latin": row["genus_latin"] or "",
                    "sheet_name": row["sheet_name"],
                    "is_builtin": bool(row["is_builtin"]),
                    "category": "P" if is_phage_rule else "B",
                    "is_phage": is_phage_rule,
                    "notes": row["notes"] or "",
                    "in_stock_count": len(serials),
                    "box_count": len(box_sets.get(code, set())),
                    "max_serial": max_serial,
                    "gap_serials": gaps[:20],
                    "gap_count": len(gaps),
                    "next_serial": next_serial,
                    "next_sample_code": next_slot["sample_code"],
                    "next_position": next_slot["position"],
                    "updated_at": row["updated_at"],
                }
            )
        return results

    def upsert_genus_rule(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """新增或更新实验室细菌属码规则。"""
        code = str(payload.get("genus_code") or "").strip().upper()
        if not _GENUS_CODE_PATTERN.match(code):
            raise ValueError("属码必须为 4 位大写字母（或杂菌简码 ZJ）")
        genus_cn = str(payload.get("genus_cn") or "").strip()
        if not genus_cn:
            raise ValueError("必须填写中文属名")
        genus_latin = str(payload.get("genus_latin") or "").strip()
        sheet_name = str(payload.get("sheet_name") or ("杂菌" if code == "ZJ" else code)).strip()
        notes = str(payload.get("notes") or "").strip()
        now = _utc_now_iso()

        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT is_builtin, created_at FROM biobank_genus_rules WHERE genus_code = ?",
                (code,),
            ).fetchone()
            is_builtin = int(existing["is_builtin"]) if existing is not None else 0
            created_at = str(existing["created_at"]) if existing and existing["created_at"] else now
            conn.execute(
                """
                INSERT OR REPLACE INTO biobank_genus_rules (
                    genus_code, genus_cn, genus_latin, sheet_name, is_builtin, notes, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, genus_cn, genus_latin, sheet_name, is_builtin, notes, created_at, now),
            )
            from ..cloud_db import write_hooks

            saved_rule = conn.execute(
                "SELECT * FROM biobank_genus_rules WHERE genus_code = ?",
                (code,),
            ).fetchone()
            touched_targets = (
                write_hooks.record_genus_rule_upsert_in_tx(conn, dict(saved_rule))
                if saved_rule is not None
                else []
            )
            conn.commit()
            if touched_targets:
                write_hooks.emit_after_commit(touched_targets)
        finally:
            conn.close()
        rule = next(r for r in self.list_genus_rules_with_stats() if r["genus_code"] == code)
        if bool(payload.get("create_remote_sheet")):
            try:
                remote_res = self.create_remote_genus_sheet(
                    {
                        "connector_id": payload.get("connector_id"),
                        "genus_code": code,
                        "genus_cn": genus_cn,
                        "genus_latin": genus_latin,
                        "sheet_name": sheet_name,
                    }
                )
            except Exception as exc:
                remote_res = {"ok": False, "error_code": "write_failed", "message": str(exc)}
            rule["remote_sheet_result"] = remote_res
        return rule

    def create_remote_genus_sheet(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """按标准 20 列模板在远端在线表格中确认或新建属码分表。"""
        code = str(payload.get("genus_code") or "").strip().upper()
        if not _GENUS_CODE_PATTERN.match(code):
            raise ValueError("属码必须为 4 位大写字母（或杂菌简码 ZJ）")

        genus_cn = str(payload.get("genus_cn") or "").strip()
        genus_latin = str(payload.get("genus_latin") or "").strip()
        sheet_name = str(payload.get("sheet_name") or "").strip()

        if not genus_cn or not sheet_name:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT genus_cn, genus_latin, sheet_name FROM biobank_genus_rules WHERE genus_code = ?",
                    (code,),
                ).fetchone()
            finally:
                conn.close()
            if row is not None:
                genus_cn = genus_cn or str(row["genus_cn"] or code)
                genus_latin = genus_latin or str(row["genus_latin"] or "")
                sheet_name = sheet_name or str(row["sheet_name"] or ("杂菌" if code == "ZJ" else code))

        sheet_name = sheet_name or ("杂菌" if code == "ZJ" else code)
        genus_cn = genus_cn or code
        target_sample_type = "Phage" if is_phage_genus_code(code) else "Bacteria"
        with _LOCAL_COMMIT_LOCK:
            connector = self._resolve_strain_connector(
                payload.get("connector_id"),
                sample_type=target_sample_type,
            )
            if connector is None:
                return {
                    "ok": False,
                    "error_code": "no_connector",
                    "sheet_name": sheet_name,
                    "message": "未找到已启用的菌毒种库在线连接器，仅已保存本地属码规则。",
                }
            writer = self._build_remote_writer(connector)
            if writer is None:
                return {
                    "ok": False,
                    "error_code": "not_supported",
                    "sheet_name": sheet_name,
                    "message": f"连接器类型 {connector.get('plugin_id')} 暂不支持自动新建远端属表。",
                }
            secrets = self.pipeline.secret_store.get_secrets(connector["id"])
            return writer.ensure_genus_sheet(
                connector.get("config") or {},
                secrets,
                genus_code=code,
                genus_cn=genus_cn,
                genus_latin=genus_latin,
                sheet_name=sheet_name,
            )

    @staticmethod
    def _extract_summary_code_pairs(row: Sequence[Any]) -> List[Tuple[str, str]]:
        """从编码汇总单行提取 (属码, 中文属名)，兼容 `[名称, 细菌, 噬菌体]`、`[名称, 噬菌体]` 与 `[属码, 中文属名]`。"""
        if not row or len(row) < 2:
            return []
        first = str(row[0]).strip() if row[0] is not None else ""
        if not first:
            return []
        if _GENUS_CODE_PATTERN.match(first.upper()):
            cn = str(row[1]).strip() if row[1] is not None else ""
            if cn and not _GENUS_CODE_PATTERN.match(cn.upper()):
                return [(first.upper(), cn)]
            return []
        pairs: List[Tuple[str, str]] = []
        for cell in row[1:]:
            code = str(cell).strip().upper() if cell is not None else ""
            if _GENUS_CODE_PATTERN.match(code):
                pairs.append((code, first))
        return pairs

    def sync_genus_rules_from_connector(self, connector_id: Optional[str] = None) -> Dict[str, Any]:
        """从远端在线表格 `编码汇总` 工作表同步增量细菌与噬菌体属码。"""
        connector = self._resolve_strain_connector(connector_id)
        if connector is None:
            raise KeyError("未找到可用的菌毒种库在线连接器")
        _rec, dataset, _t, _n, _s = self.pipeline._fetch_and_normalize_detailed(  # noqa: SLF001
            connector["id"],
            sheet_id="编码汇总",
            target_type="strain_records",
            layout_mode="long_table",
            mapping=None,
            panel_id=None,
            raw_text=None,
            force_refresh=True,
        )
        added = 0
        now = _utc_now_iso()
        resolver = self._get_genus_resolver()
        conn = self._connect()
        try:
            changed_codes: set[str] = set()
            for row in dataset.rows:
                for code, cn_name in self._extract_summary_code_pairs(row):
                    genus_latin = ""
                    if resolver is not None and code != "ZJ":
                        try:
                            resolved = resolver(cn_name, "")
                            if isinstance(resolved, dict):
                                genus_latin = str(resolved.get("genus_latin") or "").strip()
                        except Exception as exc:
                            logger.debug("同步属码自动补全拉丁属名失败 (%s): %s", cn_name, exc)
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO biobank_genus_rules (
                            genus_code, genus_cn, genus_latin, sheet_name, is_builtin, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, 0, ?, ?)
                        """,
                        (code, cn_name, genus_latin, "杂菌" if code == "ZJ" else code, now, now),
                    )
                    added += int(cur.rowcount or 0)
                    if cur.rowcount:
                        changed_codes.add(code)
                    if cur.rowcount == 0 and genus_latin:
                        upd_cur = conn.execute(
                            """
                            UPDATE biobank_genus_rules
                            SET genus_latin = ?, updated_at = ?
                            WHERE genus_code = ? AND COALESCE(TRIM(genus_latin), '') = ''
                            """,
                            (genus_latin, now, code),
                        )
                        if upd_cur.rowcount:
                            changed_codes.add(code)
            from ..cloud_db import write_hooks

            touched_targets: List[str] = []
            if changed_codes:
                code_list = sorted(changed_codes)
                rule_rows = conn.execute(
                    f"SELECT * FROM biobank_genus_rules WHERE genus_code IN ({','.join('?' for _ in code_list)})",
                    code_list,
                ).fetchall()
                for rule_row in rule_rows:
                    for target in write_hooks.record_genus_rule_upsert_in_tx(
                        conn, dict(rule_row)
                    ):
                        if target not in touched_targets:
                            touched_targets.append(target)
            conn.commit()
            if touched_targets:
                write_hooks.emit_after_commit(touched_targets)
        finally:
            conn.close()
        return {"ok": True, "added_count": added, "rules": self.list_genus_rules_with_stats()}

    def _load_connector_cached_sheets(
        self,
        connector: Optional[Dict[str, Any]],
    ) -> List[Tuple[Any, Any, List[int]]]:
        if connector is None:
            return []
        plugin_id = str(connector.get("plugin_id") or "")
        cfg = dict(connector.get("config") or {})
        if plugin_id == "tencent_docs_browser":
            try:
                return TencentDocsBrowserConnector().read_cached_export_indexed(cfg, ignore_ttl=True)
            except Exception as exc:
                logger.debug("读取连接器隔离缓存工作簿失败（已忽略）: %s", exc)
                return []
        xlsx_path: Optional[Path] = None
        if plugin_id == "local_file_sync":
            raw_p = str(cfg.get("path") or "").strip()
            if raw_p:
                cand = Path(raw_p).expanduser().resolve()
                if cand.is_file() and cand.suffix.lower() == ".xlsx":
                    xlsx_path = cand
        if xlsx_path is None:
            return []
        try:
            return parse_xlsx_workbook_sheets_indexed(xlsx_path)
        except Exception as exc:
            logger.debug("解析连接器缓存工作簿失败（已忽略）: %s", exc)
            return []

    def _build_row_locator_from_sheets(
        self,
        sheets: List[Tuple[Any, Any, List[int]]],
    ) -> Dict[str, Dict[str, int]]:
        locator: Dict[str, Dict[str, int]] = {}
        for meta, ds, row_nums in sheets:
            lowered = {str(h).strip().lower(): i for i, h in enumerate(ds.headers)}
            loc_idx = lowered.get("保存位置") or lowered.get("位置")
            if loc_idx is None:
                loc_idx = lowered.get("location")
            if loc_idx is None:
                continue
            sheet_map: Dict[str, int] = {}
            for offset, r in enumerate(ds.rows):
                if loc_idx < len(r) and r[loc_idx]:
                    pos = str(r[loc_idx]).strip().upper()
                    if pos and pos not in sheet_map:
                        excel_row = row_nums[offset] if offset < len(row_nums) else (offset + 2)
                        sheet_map[pos] = excel_row
            locator[meta.title.strip()] = sheet_map
        return locator

    def _load_known_remote_sheet_names(self, connector: Optional[Dict[str, Any]]) -> List[str]:
        sheets = self._load_connector_cached_sheets(connector)
        return [str(meta.title).strip() for meta, _ds, _rows in sheets if str(meta.title).strip()]

    def _load_row_locator(self, connector: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
        return self._build_row_locator_from_sheets(self._load_connector_cached_sheets(connector))

    def _refresh_from_remote_before_plan(self, connector_id: str) -> Tuple[bool, Optional[str]]:
        try:
            _rec, dataset, resolved_target, normalized, clean_stats = (
                self.pipeline._fetch_and_normalize_detailed(  # noqa: SLF001
                    connector_id,
                    sheet_id=ALL_STRAIN_SHEETS_ID,
                    target_type="strain_records",
                    layout_mode="long_table",
                    mapping=None,
                    panel_id=None,
                    raw_text=None,
                    force_refresh=True,
                )
            )
            self.pipeline.commit_sync(
                connector_id,
                sheet_id=ALL_STRAIN_SHEETS_ID,
                target_type="strain_records",
                conflict_strategy="overwrite_remote",
                skip_unchanged_rows=True,
                preloaded=(dataset, resolved_target, normalized, clean_stats),
            )
            return True, None
        except Exception as exc:
            logger.warning("保藏算号前刷新远端在线表失败，将按本地最新缓存算号: %s", exc)
            return False, str(exc)

    def _collect_records_snapshot(
        self,
        conn: sqlite3.Connection,
    ) -> Tuple[
        Dict[str, set[int]],
        Dict[str, Dict[int, set[int]]],
        set[str],
        Dict[str, set[str]],
        Dict[str, Dict[str, Any]],
    ]:
        """单次全表读取 records，同时产出流水号、盒孔占用、非标属、盒集合与物理核验占用表。"""
        used_map: Dict[str, set[int]] = {}
        occupied: Dict[str, Dict[int, set[int]]] = {}
        nonstandard: set[str] = set()
        box_sets: Dict[str, set[str]] = {}
        record_slots: Dict[str, Dict[str, Any]] = {}

        rows = conn.execute(
            """
            SELECT id, code_genus, code_serial, sample_code, freezer_id, box_id, position, metadata
            FROM records
            """
        ).fetchall()
        for rec in rows:
            rec_id = str(rec["id"] or "").strip()
            genus = str(rec["code_genus"] or "").strip().upper()
            serial = rec["code_serial"]
            if (not genus or serial is None) and rec["sample_code"]:
                m = re.match(r"^([A-Z]{4}|ZJ)(\d{3,6})$", str(rec["sample_code"]).strip().upper())
                if m:
                    genus = m.group(1)
                    serial = int(m.group(2))
            box_txt = str(rec["box_id"] or "").strip()
            pos_txt = str(rec["position"] or "").strip()
            freezer_txt = str(rec["freezer_id"] or "").strip()
            if genus and serial is not None:
                used_map.setdefault(genus, set()).add(int(serial))
            if genus and box_txt:
                box_sets.setdefault(genus, set()).add(box_txt)

            meta_obj = _parse_record_meta_dict(rec["metadata"])
            slots = parse_tube_slot_labels(pos_txt, meta_obj)
            logical_box = extract_logical_box_code(pos_txt, box_txt, meta_obj) if (slots or box_txt or pos_txt) else ""

            if rec_id:
                record_slots[rec_id] = {
                    "freezer_id": freezer_txt,
                    "raw_box_id": box_txt,
                    "box_code": logical_box.upper() if logical_box else "",
                    "tube_slots": {normalize_slot_label(s) for s in slots if normalize_slot_label(s)},
                }

            if not genus:
                continue
            if slots:
                box_suffix = logical_box.split("-")[-1] if "-" in logical_box else logical_box
                b_idx = box_code_to_index(box_suffix)
                s_nums = [int(s) for s in slots if str(s).isdigit()]
                if s_nums:
                    occupied.setdefault(genus, {}).setdefault(b_idx, set()).update(s_nums)
                    if len(s_nums) != DEFAULT_TUBE_COUNT or (
                        serial is not None
                        and serial_to_box_location(genus, int(serial))["position"] != pos_txt.upper()
                    ):
                        nonstandard.add(genus)
                    continue
            if serial is not None:
                std = serial_to_box_location(genus, int(serial))
                b_idx = box_code_to_index(std["box_code"])
                s_nums = [int(s) for s in std["tube_slots"] if str(s).isdigit()]
                occupied.setdefault(genus, {}).setdefault(b_idx, set()).update(s_nums)

        return used_map, occupied, nonstandard, box_sets, record_slots

    def _build_genus_rules_with_stats(
        self,
        conn: sqlite3.Connection,
        used_map: Dict[str, set[int]],
        box_sets: Dict[str, set[str]],
    ) -> List[Dict[str, Any]]:
        rule_rows = conn.execute(
            """
            SELECT genus_code, genus_cn, genus_latin, sheet_name, is_builtin, notes, created_at, updated_at
            FROM biobank_genus_rules
            ORDER BY is_builtin DESC, genus_code ASC
            """
        ).fetchall()
        results: List[Dict[str, Any]] = []
        for row in rule_rows:
            code = str(row["genus_code"]).strip().upper()
            serials = used_map.get(code, set())
            max_serial = max(serials) if serials else 0
            gaps = [num for num in range(1, max_serial + 1) if num not in serials]
            next_serial = gaps[0] if gaps else (max_serial + 1)
            next_slot = serial_to_box_location(code, next_serial)
            is_phage_rule = is_phage_genus_code(code)
            results.append(
                {
                    "genus_code": code,
                    "genus_cn": row["genus_cn"],
                    "genus_latin": row["genus_latin"],
                    "sheet_name": row["sheet_name"],
                    "is_builtin": bool(row["is_builtin"]),
                    "is_phage": is_phage_rule,
                    "category": "P" if is_phage_rule else "B",
                    "notes": row["notes"] or "",
                    "record_count": len(serials),
                    "box_count": len(box_sets.get(code, set())),
                    "gap_count": len(gaps),
                    "gap_serials_preview": gaps[:10],
                    "next_serial": next_serial,
                    "next_sample_code": next_slot["sample_code"],
                    "next_position": next_slot["position"],
                    "next_box_code": next_slot["box_code"],
                }
            )
        return results

    def _load_connector_sheets_and_locator(
        self,
        connector: Optional[Dict[str, Any]],
    ) -> Tuple[List[Tuple[Any, Any, List[int]]], List[str], Dict[str, Dict[str, int]]]:
        """按 (path, mtime_ns, size) 缓存已解析的工作簿表与保存位置索引，避免逐条加株重复解压 xlsx。"""
        if connector is None:
            return [], [], {}
        located = _resolve_local_cached_xlsx_path(connector)
        if located is not None:
            cache_id, xlsx_path = located
            try:
                st = xlsx_path.stat()
                cache_key = (cache_id, int(st.st_mtime_ns), int(st.st_size))
                with _PLAN_CACHE_LOCK:
                    hit = _PLAN_SHEET_CACHE.get(cache_key)
                if hit is not None:
                    return hit
                plugin_id = str(connector.get("plugin_id") or "")
                cfg = dict(connector.get("config") or {})
                if plugin_id == "tencent_docs_browser":
                    sheets = TencentDocsBrowserConnector().read_cached_export_indexed(cfg, ignore_ttl=True)
                else:
                    sheets = parse_xlsx_workbook_sheets_indexed(xlsx_path)
                names = [str(meta.title).strip() for meta, _ds, _rows in sheets if str(meta.title).strip()]
                locator = self._build_row_locator_from_sheets(sheets)
                entry = (sheets, names, locator)
                with _PLAN_CACHE_LOCK:
                    if len(_PLAN_SHEET_CACHE) >= _PLAN_SHEET_CACHE_MAX:
                        _PLAN_SHEET_CACHE.clear()
                    _PLAN_SHEET_CACHE[cache_key] = entry
                return entry
            except Exception as exc:
                logger.debug("缓存解析连接器工作簿失败，回退常规读取: %s", exc)
        sheets = self._load_connector_cached_sheets(connector)
        names = [str(meta.title).strip() for meta, _ds, _rows in sheets if str(meta.title).strip()]
        return sheets, names, self._build_row_locator_from_sheets(sheets)

    def plan_preservation(
        self,
        items: Sequence[Dict[str, Any]],
        *,
        connector_id: Optional[str] = None,
        refresh_remote: bool = True,
        physical_bindings: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """预检算号：可选先拉取最新远端表，再按空缺优先+顺延计算编号与冻存盒位置，并匹配物理冰箱。"""
        dominant_type = _infer_items_dominant_sample_type(items)
        connector = self._resolve_strain_connector(connector_id, sample_type=dominant_type)
        remote_refreshed = False
        remote_warning: Optional[str] = None
        if connector is not None and refresh_remote:
            remote_refreshed, remote_warning = self._refresh_from_remote_before_plan(connector["id"])
            if remote_refreshed:
                _clear_preservation_plan_caches()

        conn = self._connect()
        try:
            used_map, occupied_slots_map, nonstandard_genera, box_sets, record_slots = (
                self._collect_records_snapshot(conn)
            )
            rules = self._build_genus_rules_with_stats(conn, used_map, box_sets)
            freezers = load_freezers_rows(conn)
            # 先按本次已读取的 records 快照清理陈旧孔位占用，避免重复全表扫描
            reconcile_res = reconcile_freezer_occupancy(conn, freezers, record_slots=record_slots)
            if reconcile_res["cleared"]:
                conn.commit()
                from ..cloud_db import write_hooks

                write_hooks.emit_after_commit(("bacterial", "viral"))
        finally:
            conn.close()

        _cached_sheets, known_sheet_names, row_locator = self._load_connector_sheets_and_locator(connector)
        planned_items = allocate_slots_gap_first(
            used_map,
            items,
            rules=rules,
            row_locator_by_sheet=row_locator,
            genus_resolver=self._get_genus_resolver(),
            existing_occupied_slots_by_genus=occupied_slots_map,
            nonstandard_genera=nonstandard_genera,
        )
        binding_plan = resolve_physical_bindings_for_plan(
            freezers,
            planned_items,
            manual_bindings=physical_bindings,
        )
        known_sheet_set = set(known_sheet_names)
        rule_by_code = {str(r["genus_code"]).upper(): r for r in rules}

        all_fmt_errors: List[str] = []
        all_fmt_warnings: List[str] = []
        missing_sheet_map: Dict[str, Dict[str, Any]] = {}

        for item, item_binding in zip(planned_items, binding_plan["item_bindings"]):
            item["physical_binding"] = item_binding
            row_fmt = validate_preservation_row_format(item)
            item["format_errors"] = list(row_fmt["errors"])
            item["format_warnings"] = list(row_fmt["warnings"])
            all_fmt_errors.extend(row_fmt["errors"])
            all_fmt_warnings.extend(row_fmt["warnings"])

            target_sheet = str(item.get("sheet_name") or item.get("genus_code") or "杂菌").strip()
            is_missing = bool(known_sheet_set) and target_sheet not in known_sheet_set
            item["missing_remote_sheet"] = is_missing
            if is_missing:
                g_code = str(item.get("genus_code") or "").strip().upper()
                rule_info = rule_by_code.get(g_code, {})
                entry = missing_sheet_map.get(target_sheet)
                if entry is None:
                    missing_sheet_map[target_sheet] = {
                        "genus_code": g_code,
                        "sheet_name": target_sheet,
                        "genus_cn": str(rule_info.get("genus_cn") or g_code),
                        "genus_latin": str(rule_info.get("genus_latin") or ""),
                        "item_count": 1,
                    }
                else:
                    entry["item_count"] = int(entry["item_count"]) + 1

        return {
            "connector_id": connector["id"] if connector else None,
            "connector_name": connector["name"] if connector else None,
            "remote_refreshed": remote_refreshed,
            "remote_warning": remote_warning,
            "rules": rules,
            "items": planned_items,
            "freezer_options": binding_plan["freezer_options"],
            "box_bindings": binding_plan["box_bindings"],
            "remote_sheet_names": known_sheet_names,
            "missing_remote_sheets": list(missing_sheet_map.values()),
            "format_validation": {
                "ok": len(all_fmt_errors) == 0,
                "errors": all_fmt_errors,
                "warnings": all_fmt_warnings,
            },
        }

    def _build_remote_writer(self, connector: Optional[Dict[str, Any]]) -> Optional[RemoteSheetWriter]:
        if self.remote_writer is not None:
            return self.remote_writer
        if connector is None:
            return None
        if connector.get("plugin_id") == "tencent_docs_browser":
            return TencentDocsBrowserWriter()
        return None

    def _execute_remote_write(
        self,
        connector: Optional[Dict[str, Any]],
        items: List[Dict[str, Any]],
        *,
        allow_idempotent_existing: bool = False,
    ) -> RemoteWriteResult:
        if connector is None:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message="未关联远端在线表格连接器，仅保留本地入库记录，可复制 TSV 手动粘贴。",
            )
        writer = self._build_remote_writer(connector)
        if writer is None:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message=f"连接器类型 {connector.get('plugin_id')} 暂不支持自动直写，请复制下方 TSV 手动同步。",
            )
        secrets = self.pipeline.secret_store.get_secrets(connector["id"])
        kwargs: Dict[str, Any] = {"verify_after_write": True}
        if allow_idempotent_existing:
            try:
                sig = inspect.signature(writer.write_strain_items)
                if "allow_idempotent_existing" in sig.parameters:
                    kwargs["allow_idempotent_existing"] = True
            except (TypeError, ValueError):
                logger.debug("检查 write_strain_items 签名失败，使用基础参数。")
        return writer.write_strain_items(connector.get("config") or {}, secrets, items, **kwargs)

    def _validate_commit_preconditions(
        self,
        conn: sqlite3.Connection,
        prepared_items: List[Dict[str, Any]],
        manual_bindings: Optional[Dict[str, Dict[str, Any]]],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        existing_codes = {
            str(r["sample_code"]).strip().upper()
            for r in conn.execute("SELECT sample_code FROM records WHERE sample_code IS NOT NULL").fetchall()
        }
        seen_batch_codes: set[str] = set()
        for item in prepared_items:
            code = str(item.get("sample_code") or "").strip().upper()
            if not code:
                raise ValueError("存在未分配编号的条目，请先执行算号预检")
            if code in existing_codes:
                raise ValueError(f"菌株编号 {code} 已在本地库中存在，请重新刷新算号避免撞号")
            if code in seen_batch_codes:
                raise ValueError(f"同批次内存在重复编号 {code}")
            seen_batch_codes.add(code)

        freezers = load_freezers_rows(conn)
        # 提交前再次校准，防止预检与提交之间记录迁移/删除留下陈旧占用
        reconcile_res = reconcile_freezer_occupancy(conn, freezers)
        if reconcile_res["cleared"]:
            conn.commit()
            from ..cloud_db import write_hooks

            write_hooks.emit_after_commit(("bacterial", "viral"))
        binding_plan = resolve_physical_bindings_for_plan(
            freezers,
            prepared_items,
            manual_bindings=manual_bindings,
        )
        conflict_boxes = [b for b in binding_plan["box_bindings"] if b.get("physical_conflict")]
        if conflict_boxes:
            first_bad = conflict_boxes[0]
            raise ValueError(
                f"物理冰箱绑定冲突 ({first_bad.get('logical_box_code') or ''}): "
                f"{first_bad.get('conflict_reason') or '孔位已被占用'}"
            )
        return freezers, binding_plan

    def _persist_local_preservation_tx(
        self,
        conn: sqlite3.Connection,
        *,
        batch_id: str,
        connector: Optional[Dict[str, Any]],
        source_module: str,
        sync_to_remote: bool,
        prepared_items: List[Dict[str, Any]],
        freezers: List[Dict[str, Any]],
        binding_plan: Dict[str, Any],
        tsv_by_sheet: Dict[str, str],
        remote_excel_rows: Optional[Dict[str, int]] = None,
        remote_synced: bool = False,
        batch_status_override: Optional[str] = None,
        failed_items_count: int = 0,
        remote_error_message: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        now_utc = _utc_now_iso()
        now_local = datetime.now().isoformat()
        committed_items: List[Dict[str, Any]] = []
        entries_with_bindings: List[Dict[str, Any]] = []
        remote_row_map = remote_excel_rows or {}

        for item, item_binding in zip(prepared_items, binding_plan["item_bindings"]):
            item_id = f"pitem_{uuid.uuid4().hex[:12]}"
            record_id = f"rec_{uuid.uuid4().hex[:12]}"
            code = str(item["sample_code"]).strip().upper()
            genus_code = str(item["genus_code"]).strip().upper()
            serial_num = int(item["serial_number"])
            sheet_name = str(item.get("sheet_name") or ("杂菌" if genus_code == "ZJ" else genus_code)).strip()
            species_cn = str(item.get("species_cn") or "").strip()
            species_latin = str(item.get("species_latin") or "").strip()
            species_val = species_cn or species_latin or str(item.get("species") or code)
            source_flag = str(item.get("source_flag") or "-").strip() or "-"
            logical_box_id = str(item["box_id"])
            position = str(item["position"])
            storage_date = str(item.get("storage_date") or datetime.now().strftime("%Y-%m-%d"))
            original_code = str(item.get("original_code") or "").strip()
            phage_original_code = str(
                item.get("phage_original_code")
                or (item.get("metadata") or {}).get("phageOriginalCode")
                or ""
            ).strip()
            strain_val = original_code or phage_original_code or str(item.get("strain") or "").strip()
            country_val = str(item.get("country") or "").strip()
            source_val = str(item.get("source") or "").strip()
            raw_meta_obj = item.get("metadata")
            raw_meta_map: Dict[str, Any] = raw_meta_obj if isinstance(raw_meta_obj, dict) else {}
            if "optimal_host_code" in item and item.get("optimal_host_code") is not None:
                optimal_host_code = str(item.get("optimal_host_code") or "").strip()
            else:
                optimal_host_code = str(raw_meta_map.get("optimalHostCode") or "").strip()
            if "initial_host_code" in item and item.get("initial_host_code") is not None:
                initial_host_code = str(item.get("initial_host_code") or "").strip()
            else:
                initial_host_code = str(raw_meta_map.get("initialHostCode") or "").strip()
            raw_sample_type_hint = str(item.get("sample_type") or "").strip().lower()
            is_phage_hint = raw_sample_type_hint in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(
                genus_code
            )
            if is_phage_hint:
                host_val = str(optimal_host_code or item.get("host") or initial_host_code or "").strip()
            else:
                host_val = str(item.get("host") or optimal_host_code or initial_host_code or "").strip()
            sequence_text, has_seq_binding = _extract_sequence_from_item(item)
            explicit_seq_type = str(item.get("sequence_type") or "").strip()
            record_seq_type = explicit_seq_type or ("DNA" if has_seq_binding else None)

            logical_box_code = extract_logical_box_code(position, logical_box_id, item.get("metadata"))
            tube_slots = parse_tube_slot_labels(position, item.get("metadata"))
            is_physically_bound = bool(
                item_binding.get("freezer_id") and item_binding.get("physical_box_id")
            )
            db_freezer_id = item_binding["freezer_id"] if is_physically_bound else None
            db_shelf_id = item_binding["shelf_id"] if is_physically_bound else None
            db_cabinet_id = item_binding["cabinet_id"] if is_physically_bound else None
            db_drawer_id = item_binding["drawer_id"] if is_physically_bound else None
            db_box_id = item_binding["physical_box_id"] if is_physically_bound else logical_box_id
            passage_label, code_passage = _extract_item_passage(item)

            meta_dict = _normalize_row_metadata_for_db(
                {
                    **item,
                    "sample_code": code,
                    "genus_code": genus_code,
                    "sheet_name": sheet_name,
                    "box_code": logical_box_code or logical_box_id,
                    "position": position,
                    "storage_date": storage_date,
                    "source_flag": source_flag,
                    "original_code": original_code,
                    "passage": passage_label,
                    "sequence": sequence_text,
                }
            )
            if is_physically_bound:
                meta_dict["physicalBoxId"] = db_box_id
                meta_dict["tubeSlots"] = tube_slots
            elif str(item_binding.get("match_mode") or "").strip().lower() == "pending_placement":
                if tube_slots:
                    meta_dict["tubeSlots"] = tube_slots
                meta_dict["pendingPhysicalPlacement"] = True
            if code in remote_row_map:
                meta_dict["remoteExcelRow"] = remote_row_map[code]

            raw_sample_type = str(item.get("sample_type") or "").strip()
            is_phage = (
                raw_sample_type.lower() in {"phage", "bacteriophage", "噬菌体"}
                or is_phage_genus_code(genus_code)
            )
            record_sample_type = "Phage" if is_phage else (raw_sample_type or "Bacteria")
            record_code_category = "P" if is_phage else "B"
            if is_phage and not str(meta_dict.get("rawOrigin") or "").strip():
                if country_val and source_val:
                    if country_val in source_val:
                        meta_dict["rawOrigin"] = source_val
                    elif source_val in country_val:
                        meta_dict["rawOrigin"] = country_val
                    else:
                        meta_dict["rawOrigin"] = f"{country_val} / {source_val}"
                elif country_val or source_val:
                    meta_dict["rawOrigin"] = country_val or source_val

            initial_baseline = extract_strain_baseline_fields(
                {
                    "sample_type": record_sample_type,
                    "code_genus": genus_code,
                    "code_source": source_flag,
                    "species": species_val,
                    "strain": strain_val,
                    "position": position,
                    "collection_date": storage_date,
                    "country": country_val,
                    "source": source_val,
                    "host": host_val,
                    "metadata": meta_dict,
                }
            )
            merged_meta = merge_strain_metadata(
                None,
                meta_dict,
                connector_id=connector["id"] if connector else None,
                sheet_id=sheet_name,
                synced_at=now_local,
                missing_from_remote=False,
                baseline_fields=initial_baseline if connector else None,
            )
            conn.execute(
                """
                INSERT INTO records (
                    id, name, accession, species, strain, sample_type, sequence_type,
                    source, host, collection_date,
                    freezer_id, shelf_id, cabinet_id, drawer_id, box_id, position,
                    sample_code, code_source, code_category, code_genus, code_passage, code_serial,
                    sequence, country, metadata, added_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    code,
                    item.get("accession") or None,
                    species_val,
                    strain_val or None,
                    record_sample_type,
                    record_seq_type,
                    source_val or None,
                    host_val or None,
                    storage_date,
                    db_freezer_id,
                    db_shelf_id,
                    db_cabinet_id,
                    db_drawer_id,
                    db_box_id,
                    position,
                    code,
                    source_flag,
                    record_code_category,
                    genus_code,
                    code_passage,
                    serial_num,
                    sequence_text or None,
                    country_val or None,
                    json.dumps(merged_meta, ensure_ascii=False),
                    now_local,
                ),
            )

            resolved_excel_row = remote_row_map.get(code) or item.get("target_excel_row")
            item_remote_status = "synced" if remote_synced else ("pending" if sync_to_remote else "skipped")
            committed_entry = {
                **item,
                "id": item_id,
                "batch_id": batch_id,
                "record_id": record_id,
                "sample_code": code,
                "source_flag": source_flag,
                "genus_code": genus_code,
                "sheet_name": sheet_name,
                "serial_number": serial_num,
                "species_cn": species_cn,
                "species_latin": species_latin,
                "box_id": logical_box_id,
                "position": position,
                "physical_binding": item_binding,
                "target_excel_row": int(resolved_excel_row) if resolved_excel_row else None,
                "is_gap_fill": bool(item.get("is_gap_fill")),
                "storage_date": storage_date,
                "sample_type": record_sample_type,
                "original_code": original_code or phage_original_code,
                "passage": passage_label,
                "country": country_val,
                "source": source_val,
                "host": host_val,
                "sequence": sequence_text,
                "local_status": "committed",
                "remote_status": item_remote_status,
                "print_status": "pending",
            }
            conn.execute(
                """
                INSERT INTO preservation_batch_items (
                    id, batch_id, record_id, sample_code, source_flag, genus_code, sheet_name,
                    serial_number, species_cn, species_latin, box_id, position, target_excel_row,
                    is_gap_fill, storage_date, original_code, country, source, host, sequence, metadata_json,
                    local_status, remote_status, print_status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'committed', ?, 'pending', ?, ?)
                """,
                (
                    item_id,
                    batch_id,
                    record_id,
                    code,
                    source_flag,
                    genus_code,
                    sheet_name,
                    serial_num,
                    species_cn,
                    species_latin,
                    logical_box_id,
                    position,
                    committed_entry["target_excel_row"],
                    1 if committed_entry["is_gap_fill"] else 0,
                    storage_date,
                    original_code,
                    country_val,
                    source_val,
                    host_val,
                    sequence_text,
                    json.dumps(meta_dict, ensure_ascii=False),
                    committed_entry["remote_status"],
                    now_utc,
                    now_utc,
                ),
            )
            committed_items.append(committed_entry)
            entries_with_bindings.append(
                {
                    "record_id": record_id,
                    "sample_code": code,
                    "species": species_val,
                    "position": position,
                    "tube_slots": tube_slots,
                    "binding": item_binding,
                }
            )

        batch_status = batch_status_override or (
            "remote_synced"
            if remote_synced
            else ("pending_remote" if sync_to_remote else "local_only")
        )
        synced_count = len(committed_items) if remote_synced else 0
        conn.execute(
            """
            INSERT INTO preservation_batches (
                id, connector_id, source_module, status, total_items,
                synced_items, failed_items, print_status, remote_error, tsv_by_sheet_json,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
            """,
            (
                batch_id,
                connector["id"] if connector else None,
                source_module,
                batch_status,
                len(committed_items),
                synced_count,
                int(failed_items_count),
                remote_error_message,
                json.dumps(tsv_by_sheet, ensure_ascii=False),
                now_utc,
                now_utc,
            ),
        )
        # 历史标签仅保留最近 5 条，超出部分按最旧优先覆盖删除
        self._prune_preservation_batches_with_conn(conn)
        tour_stops = apply_physical_bindings_in_tx(conn, freezers, entries_with_bindings)
        inserted_ids = [str(entry["record_id"]) for entry in committed_items if entry.get("record_id")]
        if inserted_ids:
            from ..cloud_db import write_hooks

            placeholders = ",".join("?" for _ in inserted_ids)
            inserted_rows = [
                dict(row)
                for row in conn.execute(
                    f"SELECT * FROM records WHERE id IN ({placeholders})",
                    tuple(inserted_ids),
                ).fetchall()
            ]
            write_hooks.record_samples_upsert_in_tx(
                conn,
                old_rows_by_id={},
                new_rows=inserted_rows,
            )
        if committed_items:
            from ..cloud_db import write_hooks

            item_ids = [str(entry["id"]) for entry in committed_items]
            item_rows = conn.execute(
                f"SELECT * FROM preservation_batch_items WHERE id IN ({','.join('?' for _ in item_ids)})",
                item_ids,
            ).fetchall()
            for item_row in item_rows:
                write_hooks.record_preservation_batch_item_upsert_in_tx(
                    conn, dict(item_row)
                )
            batch_row = conn.execute(
                "SELECT * FROM preservation_batches WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if batch_row is not None:
                write_hooks.record_preservation_batch_upsert_in_tx(
                    conn,
                    dict(batch_row),
                )
        return committed_items, tour_stops

    def _prune_preservation_batches_with_conn(
        self,
        conn: sqlite3.Connection,
        keep: int = MAX_PRESERVATION_BATCHES,
    ) -> int:
        """只保留最近 keep 个保藏批次，更早的批次连同其明细一并覆盖删除。"""
        keep_count = max(1, int(keep))
        stale_rows = conn.execute(
            """
            SELECT id FROM preservation_batches
            ORDER BY created_at DESC, rowid DESC
            LIMIT -1 OFFSET ?
            """,
            (keep_count,),
        ).fetchall()
        stale_ids = [str(row["id"]) for row in stale_rows]
        if not stale_ids:
            return 0
        from ..cloud_db import write_hooks

        for stale_id in stale_ids:
            for item_row in conn.execute(
                "SELECT id, batch_id FROM preservation_batch_items WHERE batch_id = ?",
                (stale_id,),
            ).fetchall():
                write_hooks.record_preservation_batch_item_delete_in_tx(
                    conn, str(item_row["id"])
                )
            write_hooks.record_preservation_batch_delete_in_tx(conn, stale_id)
        pairs = [(batch_id,) for batch_id in stale_ids]
        conn.executemany("DELETE FROM preservation_batch_items WHERE batch_id = ?", pairs)
        conn.executemany("DELETE FROM preservation_batches WHERE id = ?", pairs)
        logger.info(
            "历史保藏批次裁剪：保留最近 %d 条，删除 %d 条陈旧批次", keep_count, len(stale_ids)
        )
        return len(stale_ids)

    def _persist_preservation_in_conn(
        self,
        *,
        batch_id: str,
        connector: Optional[Dict[str, Any]],
        source_module: str,
        sync_to_remote: bool,
        prepared_items: List[Dict[str, Any]],
        freezers: List[Dict[str, Any]],
        binding_plan: Dict[str, Any],
        tsv_by_sheet: Dict[str, str],
        remote_excel_rows: Optional[Dict[str, int]] = None,
        remote_synced: bool = False,
        batch_status_override: Optional[str] = None,
        failed_items_count: int = 0,
        remote_error_message: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """在单次数据库事务中落盘保藏批次、菌株记录与物理冰箱绑定。"""
        conn = self._connect()
        try:
            committed_items, tour_stops = self._persist_local_preservation_tx(
                conn,
                batch_id=batch_id,
                connector=connector,
                source_module=source_module,
                sync_to_remote=sync_to_remote,
                prepared_items=prepared_items,
                freezers=freezers,
                binding_plan=binding_plan,
                tsv_by_sheet=tsv_by_sheet,
                remote_excel_rows=remote_excel_rows,
                remote_synced=remote_synced,
                batch_status_override=batch_status_override,
                failed_items_count=failed_items_count,
                remote_error_message=remote_error_message,
            )
            conn.commit()
            from ..cloud_db import write_hooks

            touched_targets: set[str] = set()
            for entry in committed_items:
                sample_t = str(entry.get("sample_type") or "").strip().lower()
                gcode = str(entry.get("genus_code") or "").strip().upper()
                is_phage = sample_t in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(gcode)
                touched_targets.add("viral" if is_phage else "bacterial")
            if tour_stops:
                touched_targets.update(["bacterial", "viral"])
            if touched_targets:
                write_hooks.emit_after_commit(touched_targets)
            return committed_items, tour_stops
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _link_sequences_after_commit(
        self,
        committed_items: List[Dict[str, Any]],
        source_module: str,
    ) -> List[str]:
        """将已落盘条目的 16S 序列关联写入序列库，单条失败仅记告警不回滚主库。"""
        warnings: List[str] = []
        for entry in committed_items:
            seq_txt = str(entry.get("sequence") or "").strip()
            if not seq_txt:
                continue
            sample_code = str(entry.get("sample_code") or "").strip()
            entry_type = str(entry.get("sample_type") or "").strip().lower()
            genus_code = str(entry.get("genus_code") or "").strip().upper()
            is_phage = entry_type in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(genus_code)
            seq_type_val = "WGS" if is_phage else str(entry.get("sequence_type") or "16S").strip() or "16S"
            if seq_type_val.upper() == "DNA" and not is_phage:
                seq_type_val = "16S"
            try:
                self.sequence_db.save_sequence(
                    {
                        "sample_id": entry["record_id"],
                        "sample_code": sample_code,
                        "seq_type": seq_type_val,
                        "title": f"{sample_code} ({entry.get('species_cn') or entry.get('species_latin') or seq_type_val})",
                        "sequence": seq_txt,
                        "metadata": {
                            "source_module": source_module,
                            "original_code": entry.get("original_code") or "",
                        },
                    }
                )
            except Exception as exc:
                logger.warning("关联 %s 序列失败 (%s): %s", seq_type_val, sample_code, exc)
                warnings.append(f"{sample_code}: {seq_type_val} 序列关联保存失败 ({exc})")
        return warnings

    def _refresh_connector_fingerprint_after_write(
        self,
        connector: Optional[Dict[str, Any]],
    ) -> None:
        """远端写回后仅失效导出缓存，严禁在未同步远端手工变更前旁路覆盖 last_fingerprint。"""
        if not connector or str(connector.get("plugin_id") or "") != "tencent_docs_browser":
            return
        try:
            TencentDocsBrowserConnector().invalidate_cached_export(connector.get("config") or {})
        except Exception as exc:
            logger.debug("写回后失效连接器导出缓存失败（已忽略，不影响保藏结果）: %s", exc)

    def _handle_remote_first_failure(
        self,
        *,
        batch_id: str,
        connector: Optional[Dict[str, Any]],
        source_module: str,
        prepared_items: List[Dict[str, Any]],
        freezers: List[Dict[str, Any]],
        manual_bindings: Optional[Dict[str, Dict[str, Any]]],
        tsv_by_sheet: Dict[str, str],
        remote_result: RemoteWriteResult,
    ) -> Dict[str, Any]:
        """处理 remote_first 远端未全量成功时的分支：全败不落盘，部分分表成功则局部落盘。"""
        synced_set = {
            str(c).strip().upper()
            for c in remote_result.synced_codes
            if str(c).strip()
        }
        synced_items_subset = [
            it
            for it in prepared_items
            if str(it.get("sample_code") or "").strip().upper() in synced_set
        ]
        if not synced_set or not synced_items_subset:
            return {
                "ok": False,
                "write_mode": "remote_first",
                "partial_committed": False,
                "committed_codes": [],
                "failed_codes": [
                    str(it.get("sample_code") or "").strip().upper()
                    for it in prepared_items
                ],
                "batch": None,
                "items": [],
                "label_print_payload": None,
                "tsv_by_sheet": tsv_by_sheet,
                "remote_result": remote_result.model_dump(),
                "physical_tour_stops": [],
                "sequence_warnings": [],
            }

        failed_items_subset = [
            it
            for it in prepared_items
            if str(it.get("sample_code") or "").strip().upper() not in synced_set
        ]
        failed_codes = [
            str(it.get("sample_code") or "").strip().upper()
            for it in failed_items_subset
        ]
        subset_binding_plan = resolve_physical_bindings_for_plan(
            freezers,
            synced_items_subset,
            manual_bindings=manual_bindings,
        )
        subset_remote_rows = _extract_written_row_map(remote_result, allowed_codes=synced_set)
        subset_tsv = build_tsv_by_sheet(synced_items_subset)
        failed_tsv = build_tsv_by_sheet(failed_items_subset) if failed_items_subset else subset_tsv

        committed_items, tour_stops = self._persist_preservation_in_conn(
            batch_id=batch_id,
            connector=connector,
            source_module=source_module,
            sync_to_remote=True,
            prepared_items=synced_items_subset,
            freezers=freezers,
            binding_plan=subset_binding_plan,
            tsv_by_sheet=subset_tsv,
            remote_excel_rows=subset_remote_rows,
            remote_synced=True,
            batch_status_override="partial_synced",
            failed_items_count=len(failed_codes),
            remote_error_message=remote_result.message,
        )
        seq_warnings = self._link_sequences_after_commit(committed_items, source_module)
        self._refresh_connector_fingerprint_after_write(connector)
        batch_data = self.get_batch(batch_id)
        print_payload = build_label_print_payload(batch_data["batch"], batch_data["items"])
        self.printer_adapter.enqueue_print_job(print_payload)
        return {
            "ok": False,
            "write_mode": "remote_first",
            "partial_committed": True,
            "committed_codes": sorted(synced_set),
            "failed_codes": failed_codes,
            **batch_data,
            "label_print_payload": print_payload,
            "tsv_by_sheet": failed_tsv,
            "remote_result": remote_result.model_dump(),
            "physical_tour_stops": tour_stops,
            "sequence_warnings": seq_warnings,
        }

    def commit_preservation(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """支持 `remote_first`（先写远端并校验再落本地）与 `local_fallback` 两种写入策略的原子保藏提交。"""
        with _LOCAL_COMMIT_LOCK:
            return self._commit_preservation_locked(payload)

    def _commit_preservation_locked(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        raw_items: List[Dict[str, Any]] = list(payload.get("items") or [])
        if not raw_items:
            raise ValueError("待保藏菌株列表不能为空")

        connector_id = payload.get("connector_id")
        dominant_type = _infer_items_dominant_sample_type(raw_items)
        connector = self._resolve_strain_connector(connector_id, sample_type=dominant_type)
        source_module = str(payload.get("source_module") or "manual").strip()
        sync_to_remote = bool(payload.get("sync_to_remote", True))
        raw_mode = str(payload.get("write_mode") or self.default_write_mode).strip()
        write_mode = "remote_first" if raw_mode == "remote_first" else "local_fallback"
        explicit_bindings = payload.get("physical_bindings")
        manual_bindings = _derive_manual_bindings_from_items(
            raw_items,
            explicit_bindings if isinstance(explicit_bindings, dict) else None,
        )

        batch_id = f"pres_{uuid.uuid4().hex[:12]}"
        prepared_items = _prepare_items_for_binding(raw_items)
        req_check = validate_preservation_required_fields(prepared_items)
        if not req_check["ok"]:
            raise ValueError(f"保藏必填项未完善: {'; '.join(req_check['errors'][:3])}")
        tsv_by_sheet = build_tsv_by_sheet(prepared_items)

        conn = self._connect()
        try:
            freezers, binding_plan = self._validate_commit_preconditions(conn, prepared_items, manual_bindings)
        finally:
            conn.close()

        remote_result: Optional[RemoteWriteResult] = None
        remote_excel_rows: Dict[str, int] = {}

        if write_mode == "remote_first" and sync_to_remote:
            fmt_check = validate_preservation_items_format(prepared_items)
            if not fmt_check["ok"]:
                raise ValueError(f"保藏格式校验未通过: {'; '.join(fmt_check['errors'][:3])}")
            remote_result = self._execute_remote_write(connector, prepared_items)
            if not remote_result.ok:
                return self._handle_remote_first_failure(
                    batch_id=batch_id,
                    connector=connector,
                    source_module=source_module,
                    prepared_items=prepared_items,
                    freezers=freezers,
                    manual_bindings=manual_bindings,
                    tsv_by_sheet=tsv_by_sheet,
                    remote_result=remote_result,
                )
            remote_excel_rows = _extract_written_row_map(remote_result)

        committed_items, tour_stops = self._persist_preservation_in_conn(
            batch_id=batch_id,
            connector=connector,
            source_module=source_module,
            sync_to_remote=sync_to_remote,
            prepared_items=prepared_items,
            freezers=freezers,
            binding_plan=binding_plan,
            tsv_by_sheet=tsv_by_sheet,
            remote_excel_rows=remote_excel_rows,
            remote_synced=bool(remote_result and remote_result.ok),
        )

        seq_warnings = self._link_sequences_after_commit(committed_items, source_module)

        if write_mode == "remote_first" and sync_to_remote and remote_result and remote_result.ok:
            self._refresh_connector_fingerprint_after_write(connector)
        elif write_mode != "remote_first" and sync_to_remote:
            remote_result = self._execute_remote_write(connector, committed_items)
            self._apply_remote_write_outcome(batch_id, committed_items, remote_result)
            if remote_result.ok or remote_result.synced_codes:
                self._refresh_connector_fingerprint_after_write(connector)

        batch_data = self.get_batch(batch_id)
        print_payload = build_label_print_payload(batch_data["batch"], batch_data["items"])
        self.printer_adapter.enqueue_print_job(print_payload)
        return {
            "ok": True,
            "write_mode": write_mode,
            **batch_data,
            "label_print_payload": print_payload,
            "tsv_by_sheet": tsv_by_sheet,
            "remote_result": remote_result.model_dump() if remote_result else None,
            "physical_tour_stops": tour_stops,
            "sequence_warnings": seq_warnings,
        }

    def _update_record_remote_excel_row(
        self,
        conn: sqlite3.Connection,
        item: Dict[str, Any],
        code: str,
        excel_row: int,
    ) -> None:
        """将远端写入确认后的 Excel 行号回填到 records.metadata.remoteExcelRow。"""
        rec_row = None
        rec_id = item.get("record_id")
        if rec_id:
            rec_row = conn.execute(
                "SELECT id, metadata FROM records WHERE id = ?",
                (rec_id,),
            ).fetchone()
        if rec_row is None:
            rec_row = conn.execute(
                "SELECT id, metadata FROM records WHERE UPPER(sample_code) = ?",
                (code,),
            ).fetchone()
        if rec_row is None:
            return
        try:
            meta_obj = json.loads(rec_row["metadata"] or "{}") if rec_row["metadata"] else {}
        except Exception as exc:
            logger.warning("解析 records.metadata 失败 (%s): %s", code, exc)
            meta_obj = {}
        if not isinstance(meta_obj, dict):
            meta_obj = {}
        old_full = conn.execute("SELECT * FROM records WHERE id = ?", (rec_row["id"],)).fetchone()
        old_map = {str(rec_row["id"]): dict(old_full)} if old_full is not None else {}
        meta_obj["remoteExcelRow"] = int(excel_row)
        conn.execute(
            "UPDATE records SET metadata = ? WHERE id = ?",
            (json.dumps(meta_obj, ensure_ascii=False), rec_row["id"]),
        )
        new_full = conn.execute("SELECT * FROM records WHERE id = ?", (rec_row["id"],)).fetchone()
        if new_full is not None:
            from ..cloud_db import write_hooks

            write_hooks.record_samples_upsert_in_tx(conn, old_rows_by_id=old_map, new_rows=[dict(new_full)])

    def _apply_remote_write_outcome(
        self,
        batch_id: str,
        items: List[Dict[str, Any]],
        result: RemoteWriteResult,
    ) -> None:
        synced_set = {str(c).strip().upper() for c in result.synced_codes if str(c).strip()}
        excel_row_map = _extract_written_row_map(result)
        now_utc = _utc_now_iso()
        conn = self._connect()
        try:
            synced_cnt = 0
            failed_cnt = 0
            changed_item_ids: List[str] = []
            changed_record_ids: List[str] = []
            changed_record_codes: List[str] = []
            for item in items:
                code = str(item["sample_code"]).strip().upper()
                if result.ok or code in synced_set:
                    item_status = "synced"
                    synced_cnt += 1
                    err_msg = None
                    excel_row = excel_row_map.get(code)
                else:
                    item_status = "failed"
                    failed_cnt += 1
                    err_msg = result.message
                    excel_row = None
                conn.execute(
                    """
                    UPDATE preservation_batch_items
                    SET remote_status = ?, error_message = ?,
                        target_excel_row = COALESCE(?, target_excel_row),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (item_status, err_msg, excel_row, now_utc, item["id"]),
                )
                if item_status == "synced" and excel_row is not None:
                    self._update_record_remote_excel_row(conn, item, code, excel_row)
                if item_status == "synced":
                    changed_item_ids.append(str(item.get("id") or ""))
                    rec_id = str(item.get("record_id") or "").strip()
                    if rec_id:
                        changed_record_ids.append(rec_id)
                    changed_record_codes.append(code)
            batch_status = "remote_synced" if failed_cnt == 0 else "remote_failed"
            conn.execute(
                """
                UPDATE preservation_batches
                SET status = ?, synced_items = ?, failed_items = ?, remote_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    batch_status,
                    synced_cnt,
                    failed_cnt,
                    None if failed_cnt == 0 else result.message,
                    now_utc,
                    batch_id,
                ),
            )
            touched_targets = self._record_preservation_changes_in_tx(
                conn,
                record_ids=changed_record_ids,
                record_codes=changed_record_codes,
                item_ids=changed_item_ids,
                batch_id=batch_id,
            )
            conn.commit()
            if touched_targets:
                from ..cloud_db import write_hooks

                write_hooks.emit_after_commit(touched_targets)
        finally:
            conn.close()

    def retry_remote_sync(self, batch_id: str) -> Dict[str, Any]:
        """对远端未同步或写回失败的保藏批次重试同步写入（开启幂等跳过防部分已落盘卡死）。"""
        with _LOCAL_COMMIT_LOCK:
            data = self.get_batch(batch_id)
            batch = data["batch"]
            items = data["items"]
            pending_items = [it for it in items if it.get("remote_status") != "synced"]
            if not pending_items:
                return {
                    **data,
                    "label_print_payload": build_label_print_payload(batch, items),
                    "tsv_by_sheet": batch.get("tsv_by_sheet") or {},
                    "remote_result": RemoteWriteResult(
                        ok=True,
                        verified=True,
                        synced_codes=[str(it["sample_code"]) for it in items],
                        message="该批次记录已全部同步到远端文档。",
                    ).model_dump(),
                }

            connector = self._resolve_strain_connector(batch.get("connector_id"))
            result = self._execute_remote_write(
                connector,
                pending_items,
                allow_idempotent_existing=True,
            )
            self._apply_remote_write_outcome(batch_id, pending_items, result)

            # 全批次总数重算（含之前已成功条目）
            updated_data = self.get_batch(batch_id)
            all_items = updated_data["items"]
            synced_total = sum(1 for it in all_items if it.get("remote_status") == "synced")
            failed_total = len(all_items) - synced_total
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE preservation_batches
                    SET status = ?, synced_items = ?, failed_items = ?, remote_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        "remote_synced" if failed_total == 0 else "remote_failed",
                        synced_total,
                        failed_total,
                        None if failed_total == 0 else result.message,
                        _utc_now_iso(),
                        batch_id,
                    ),
                )
                conn.commit()
            finally:
                conn.close()

            if result.ok or result.synced_codes:
                self._refresh_connector_fingerprint_after_write(connector)

            final_data = self.get_batch(batch_id)
            return {
                **final_data,
                "label_print_payload": build_label_print_payload(final_data["batch"], final_data["items"]),
                "tsv_by_sheet": final_data["batch"].get("tsv_by_sheet") or {},
                "remote_result": result.model_dump(),
            }

    def list_batches(self, limit: int = MAX_PRESERVATION_BATCHES) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            # 历史标签最多保留最近 5 条，读取时顺带收敛清理存量超出部分
            if self._prune_preservation_batches_with_conn(conn):
                conn.commit()
            rows = conn.execute(
                "SELECT * FROM preservation_batches ORDER BY created_at DESC LIMIT ?",
                (max(1, min(MAX_PRESERVATION_BATCHES, int(limit))),),
            ).fetchall()
            batch_ids = [str(r["id"]) for r in rows]
            missing_counts: Dict[str, int] = {bid: 0 for bid in batch_ids}
            missing_info_counts: Dict[str, int] = {bid: 0 for bid in batch_ids}
            missing_field_sets: Dict[str, List[str]] = {bid: [] for bid in batch_ids}
            if batch_ids:
                placeholders = ",".join("?" for _ in batch_ids)
                item_rows = conn.execute(
                    f"""
                    SELECT batch_id, genus_code, species_cn, species_latin, storage_date,
                           original_code, host, metadata_json
                    FROM preservation_batch_items
                    WHERE batch_id IN ({placeholders})
                    """,
                    batch_ids,
                ).fetchall()
                for it_row in item_rows:
                    bid = str(it_row["batch_id"])
                    if not _parse_existing_passage_from_row(it_row["metadata_json"]):
                        missing_counts[bid] = missing_counts.get(bid, 0) + 1
                    row_missing = _inspect_batch_item_missing_label_fields(it_row)
                    if row_missing:
                        missing_info_counts[bid] = missing_info_counts.get(bid, 0) + 1
                        bucket = missing_field_sets.setdefault(bid, [])
                        for lbl in row_missing:
                            if lbl not in bucket:
                                bucket.append(lbl)
            out: List[Dict[str, Any]] = []
            for r in rows:
                bid = str(r["id"])
                out.append(
                    {
                        "id": r["id"],
                        "connector_id": r["connector_id"],
                        "source_module": r["source_module"],
                        "status": r["status"],
                        "total_items": int(r["total_items"] or 0),
                        "synced_items": int(r["synced_items"] or 0),
                        "failed_items": int(r["failed_items"] or 0),
                        "missing_passage_count": missing_counts.get(bid, 0),
                        "missing_info_count": missing_info_counts.get(bid, 0),
                        "missing_fields_summary": missing_field_sets.get(bid, []),
                        "print_status": r["print_status"],
                        "remote_error": r["remote_error"],
                        "tsv_by_sheet": json.loads(r["tsv_by_sheet_json"] or "{}"),
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                    }
                )
            return out
        finally:
            conn.close()

    def get_batch(self, batch_id: str) -> Dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM preservation_batches WHERE id = ?", (batch_id,)).fetchone()
            if row is None:
                raise KeyError(f"保藏批次不存在: {batch_id}")
            item_rows = conn.execute(
                "SELECT * FROM preservation_batch_items WHERE batch_id = ? ORDER BY created_at ASC, rowid ASC",
                (batch_id,),
            ).fetchall()
            batch_dict = {
                "id": row["id"],
                "connector_id": row["connector_id"],
                "source_module": row["source_module"],
                "status": row["status"],
                "total_items": int(row["total_items"] or 0),
                "synced_items": int(row["synced_items"] or 0),
                "failed_items": int(row["failed_items"] or 0),
                "print_status": row["print_status"],
                "remote_error": row["remote_error"],
                "tsv_by_sheet": json.loads(row["tsv_by_sheet_json"] or "{}"),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            items_list: List[Dict[str, Any]] = []
            for it in item_rows:
                meta_obj = json.loads(it["metadata_json"] or "{}")
                meta_tube_count = (
                    normalize_tube_count(meta_obj.get("tubeCount"))
                    if isinstance(meta_obj, dict) and meta_obj.get("tubeCount") is not None
                    else DEFAULT_TUBE_COUNT
                )
                parsed_slots = parse_tube_slot_labels(
                    it["position"],
                    meta_obj if isinstance(meta_obj, dict) else None,
                )
                if not parsed_slots:
                    slot_info = serial_to_box_location(
                        str(it["genus_code"]),
                        int(it["serial_number"]),
                        tube_count=meta_tube_count,
                    )
                    parsed_slots = list(slot_info["tube_slots"])
                resolved_tube_count = normalize_tube_count(
                    (meta_obj.get("tubeCount") if isinstance(meta_obj, dict) else None)
                    or len(parsed_slots)
                )
                it_keys = set(it.keys())
                item_genus = str(it["genus_code"] or "").strip().upper()
                item_sample_type = "Phage" if is_phage_genus_code(item_genus) else "Bacteria"
                item_passage, _ = (
                    normalize_passage_value(meta_obj.get("passageNumber") or meta_obj.get("passage"))
                    if isinstance(meta_obj, dict)
                    else ("", None)
                )
                items_list.append(
                    {
                        "id": it["id"],
                        "batch_id": it["batch_id"],
                        "record_id": it["record_id"],
                        "sample_code": it["sample_code"],
                        "sample_type": item_sample_type,
                        "source_flag": it["source_flag"],
                        "genus_code": it["genus_code"],
                        "sheet_name": it["sheet_name"],
                        "serial_number": int(it["serial_number"]),
                        "species_cn": it["species_cn"] or "",
                        "species_latin": it["species_latin"] or "",
                        "box_id": it["box_id"],
                        "position": it["position"],
                        "tube_slots": parsed_slots,
                        "tube_count": resolved_tube_count,
                        "target_excel_row": it["target_excel_row"],
                        "is_gap_fill": bool(it["is_gap_fill"]),
                        "storage_date": it["storage_date"] or "",
                        "original_code": it["original_code"] or "",
                        "passage": item_passage,
                        "country": (it["country"] or "") if "country" in it_keys else "",
                        "source": it["source"] or "",
                        "host": it["host"] or "",
                        "sequence": it["sequence"] or "",
                        "metadata": meta_obj,
                        "local_status": it["local_status"],
                        "remote_status": it["remote_status"],
                        "print_status": it["print_status"],
                        "error_message": it["error_message"],
                    }
                )
            return {"batch": batch_dict, "items": items_list}
        finally:
            conn.close()

    def get_batch_print_payload(self, batch_id: str) -> Dict[str, Any]:
        data = self.get_batch(batch_id)
        return build_label_print_payload(data["batch"], data["items"])

    def mark_batch_printed(self, batch_id: str, status: str = "printed") -> Dict[str, Any]:
        """在标签实际下发打印成功后回写批次与明细的 print_status。"""
        clean_status = str(status or "printed").strip() or "printed"
        now_utc = _utc_now_iso()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id FROM preservation_batches WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"保藏批次不存在: {batch_id}")
            conn.execute(
                "UPDATE preservation_batches SET print_status = ?, updated_at = ? WHERE id = ?",
                (clean_status, now_utc, batch_id),
            )
            conn.execute(
                "UPDATE preservation_batch_items SET print_status = ?, updated_at = ? WHERE batch_id = ?",
                (clean_status, now_utc, batch_id),
            )
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "batch_id": batch_id, "print_status": clean_status}

    def update_batch_passage(
        self,
        batch_id: str,
        *,
        passage: str = "",
        only_missing: bool = True,
        item_passages: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """为历史保藏批次补填或更新传代代数，同步写入批次明细与对应本地 records。"""
        default_pair, explicit_map = _resolve_normalized_passage_map(passage, item_passages)
        now_utc = _utc_now_iso()
        updated_items = 0
        updated_records = 0
        changed_item_ids: List[str] = []
        changed_record_ids: List[str] = []
        changed_record_codes: List[str] = []
        conn = self._connect()
        try:
            batch_row = conn.execute(
                "SELECT id FROM preservation_batches WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if batch_row is None:
                raise KeyError(f"保藏批次不存在: {batch_id}")
            item_rows = conn.execute(
                "SELECT * FROM preservation_batch_items WHERE batch_id = ? ORDER BY created_at ASC, rowid ASC",
                (batch_id,),
            ).fetchall()
            for it in item_rows:
                code = str(it["sample_code"] or "").strip().upper()
                rec_id = str(it["record_id"] or "").strip()
                explicit_pair = explicit_map.get(code) or (explicit_map.get(rec_id) if rec_id else None)
                row_only_missing = False if explicit_pair is not None else bool(only_missing)
                target_label, target_num = explicit_pair if explicit_pair is not None else default_pair
                if not target_label:
                    continue
                if _update_batch_item_passage_in_tx(
                    conn,
                    it,
                    passage_label=target_label,
                    only_missing=row_only_missing,
                    now_utc=now_utc,
                ):
                    updated_items += 1
                    changed_item_ids.append(str(it["id"]))
                if _update_record_passage_in_tx(
                    conn,
                    record_id=rec_id or None,
                    sample_code=code,
                    passage_label=target_label,
                    code_passage=target_num,
                    only_missing=row_only_missing,
                ):
                    updated_records += 1
                    if rec_id:
                        changed_record_ids.append(rec_id)
                    else:
                        changed_record_codes.append(code)
            if updated_items > 0:
                conn.execute(
                    "UPDATE preservation_batches SET updated_at = ? WHERE id = ?",
                    (now_utc, batch_id),
                )
            touched_targets = self._record_preservation_changes_in_tx(
                conn,
                record_ids=changed_record_ids,
                record_codes=changed_record_codes,
                item_ids=changed_item_ids,
                batch_id=batch_id if (updated_items > 0 or updated_records > 0) else None,
            )
            conn.commit()
            if touched_targets:
                from ..cloud_db import write_hooks

                write_hooks.emit_after_commit(touched_targets)
        finally:
            conn.close()
        return {
            "ok": True,
            "batch_id": batch_id,
            "updated_items": updated_items,
            "updated_records": updated_records,
            "label_print_payload": self.get_batch_print_payload(batch_id),
        }

    def _collect_target_records_for_backfill(
        self,
        conn: sqlite3.Connection,
        *,
        scope: str,
        sample_codes: Optional[Sequence[str]],
        record_ids: Optional[Sequence[str]],
        explicit_map: Dict[str, Tuple[str, Optional[int]]],
    ) -> List[sqlite3.Row]:
        if scope == "all_missing":
            return conn.execute("SELECT id, sample_code, code_passage, metadata FROM records").fetchall()
        if scope == "all_batches":
            batch_rows = conn.execute(
                "SELECT DISTINCT record_id, sample_code FROM preservation_batch_items"
            ).fetchall()
            target_rids = [str(r["record_id"]).strip() for r in batch_rows if r["record_id"]]
            target_codes = [str(r["sample_code"]).strip().upper() for r in batch_rows if r["sample_code"]]
        else:
            target_rids = [str(x).strip() for x in (record_ids or []) if str(x).strip()]
            target_codes = [str(x).strip().upper() for x in (sample_codes or []) if str(x).strip()]
            for key in explicit_map:
                if key.upper() not in target_codes:
                    target_codes.append(key.upper())
                if key not in target_rids:
                    target_rids.append(key)
        clauses: List[str] = []
        params: List[Any] = []
        if target_rids:
            clauses.append(f"id IN ({','.join('?' for _ in target_rids)})")
            params.extend(target_rids)
        if target_codes:
            clauses.append(f"UPPER(sample_code) IN ({','.join('?' for _ in target_codes)})")
            params.extend(target_codes)
        if not clauses:
            return []
        return conn.execute(
            f"SELECT id, sample_code, code_passage, metadata FROM records WHERE {' OR '.join(clauses)}",
            params,
        ).fetchall()

    def backfill_records_passage(
        self,
        *,
        passage: str = "",
        only_missing: bool = True,
        scope: str = "selected",
        sample_codes: Optional[Sequence[str]] = None,
        record_ids: Optional[Sequence[str]] = None,
        item_passages: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """批量或按选定记录回填过往菌株/噬菌体传代代数，同步更新 records 与关联历史保藏批次。"""
        clean_scope = str(scope or "selected").strip().lower()
        if clean_scope not in {"selected", "all_batches", "all_missing"}:
            raise ValueError(f"不支持的回填范围: {scope}")
        default_pair, explicit_map = _resolve_normalized_passage_map(passage, item_passages)
        now_utc = _utc_now_iso()
        updated_records = 0
        updated_items = 0
        changed_record_ids: List[str] = []
        changed_item_ids: List[str] = []
        changed_batch_ids: set[str] = set()
        conn = self._connect()
        try:
            rec_rows = self._collect_target_records_for_backfill(
                conn,
                scope=clean_scope,
                sample_codes=sample_codes,
                record_ids=record_ids,
                explicit_map=explicit_map,
            )
            for r in rec_rows:
                rid = str(r["id"] or "").strip()
                code = str(r["sample_code"] or "").strip().upper()
                explicit_pair = explicit_map.get(code) or explicit_map.get(rid)
                row_only_missing = False if explicit_pair is not None else bool(only_missing)
                target_label, target_num = explicit_pair if explicit_pair is not None else default_pair
                if not target_label:
                    continue
                if _update_record_passage_in_tx(
                    conn,
                    record_id=rid,
                    sample_code=code,
                    passage_label=target_label,
                    code_passage=target_num,
                    only_missing=row_only_missing,
                ):
                    updated_records += 1
                    changed_record_ids.append(rid)

            pbi_rows = conn.execute(
                "SELECT * FROM preservation_batch_items ORDER BY created_at ASC, rowid ASC"
            ).fetchall()
            target_code_set = {str(r["sample_code"] or "").strip().upper() for r in rec_rows if r["sample_code"]}
            target_rid_set = {str(r["id"] or "").strip() for r in rec_rows if r["id"]}
            for it in pbi_rows:
                code = str(it["sample_code"] or "").strip().upper()
                rid = str(it["record_id"] or "").strip()
                if clean_scope == "selected" and code not in target_code_set and rid not in target_rid_set:
                    continue
                explicit_pair = explicit_map.get(code) or (explicit_map.get(rid) if rid else None)
                row_only_missing = False if explicit_pair is not None else bool(only_missing)
                target_label, _ = explicit_pair if explicit_pair is not None else default_pair
                if not target_label:
                    continue
                if _update_batch_item_passage_in_tx(
                    conn,
                    it,
                    passage_label=target_label,
                    only_missing=row_only_missing,
                    now_utc=now_utc,
                ):
                    updated_items += 1
                    changed_item_ids.append(str(it["id"]))
                    changed_batch_ids.add(str(it["batch_id"]))
            touched_targets: List[str] = []
            if changed_batch_ids:
                for bid in sorted(changed_batch_ids):
                    conn.execute(
                        "UPDATE preservation_batches SET updated_at = ? WHERE id = ?",
                        (now_utc, bid),
                    )
            if changed_record_ids or changed_item_ids:
                targets = self._record_preservation_changes_in_tx(
                    conn,
                    record_ids=changed_record_ids,
                    item_ids=changed_item_ids,
                )
                for target in targets:
                    if target not in touched_targets:
                        touched_targets.append(target)
            for bid in sorted(changed_batch_ids):
                targets = self._record_preservation_changes_in_tx(
                    conn,
                    batch_id=bid,
                )
                for target in targets:
                    if target not in touched_targets:
                        touched_targets.append(target)
            conn.commit()
            if touched_targets:
                from ..cloud_db import write_hooks

                write_hooks.emit_after_commit(touched_targets)
        finally:
            conn.close()
        return {
            "ok": True,
            "scope": clean_scope,
            "updated_records": updated_records,
            "updated_items": updated_items,
        }

    def update_batch_label_info(
        self,
        batch_id: str,
        *,
        fields: Optional[Dict[str, str]] = None,
        only_missing: bool = True,
        item_updates: Optional[Dict[str, Dict[str, str]]] = None,
        sync_to_remote: bool = False,
        connector_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """为历史保藏批次统一或按株补填/修正打印标签核心字段，同步写回批次明细与 records。"""
        default_patch, explicit_map = _resolve_label_info_patches(fields, item_updates)
        now_utc = _utc_now_iso()
        updated_items = 0
        updated_records = 0
        changed_item_ids: List[str] = []
        changed_record_ids: List[str] = []
        changed_record_codes: List[str] = []
        changed_sample_codes: set[str] = set()
        conn = self._connect()
        try:
            batch_row = conn.execute(
                "SELECT id FROM preservation_batches WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if batch_row is None:
                raise KeyError(f"保藏批次不存在: {batch_id}")
            item_rows = conn.execute(
                "SELECT * FROM preservation_batch_items WHERE batch_id = ? ORDER BY created_at ASC, rowid ASC",
                (batch_id,),
            ).fetchall()
            for it in item_rows:
                code = str(it["sample_code"] or "").strip().upper()
                rec_id = str(it["record_id"] or "").strip()
                explicit_patch = explicit_map.get(code) or (explicit_map.get(rec_id) if rec_id else None)
                combined_patch = _build_combined_item_patch(
                    it, default_patch, explicit_patch, only_missing=only_missing
                )
                if combined_patch and _apply_label_info_to_batch_item_in_tx(
                    conn, it, combined_patch, only_missing=False, now_utc=now_utc
                ):
                    updated_items += 1
                    changed_item_ids.append(str(it["id"]))
                    changed_sample_codes.add(code)
                rec_changed = False
                if default_patch and _apply_label_info_to_record_in_tx(
                    conn, record_id=rec_id or None, sample_code=code, patch=default_patch, only_missing=only_missing
                ):
                    rec_changed = True
                if explicit_patch and _apply_label_info_to_record_in_tx(
                    conn, record_id=rec_id or None, sample_code=code, patch=explicit_patch, only_missing=False
                ):
                    rec_changed = True
                if rec_changed:
                    updated_records += 1
                    changed_sample_codes.add(code)
                    if rec_id:
                        changed_record_ids.append(rec_id)
                    else:
                        changed_record_codes.append(code)
            if updated_items > 0:
                conn.execute(
                    "UPDATE preservation_batches SET updated_at = ? WHERE id = ?",
                    (now_utc, batch_id),
                )
            touched_targets = self._record_preservation_changes_in_tx(
                conn,
                record_ids=changed_record_ids,
                record_codes=changed_record_codes,
                item_ids=changed_item_ids,
                batch_id=batch_id if (updated_items > 0 or updated_records > 0) else None,
            )
            conn.commit()
            if touched_targets:
                from ..cloud_db import write_hooks

                write_hooks.emit_after_commit(touched_targets)
        finally:
            conn.close()
        remote_push: Optional[Dict[str, Any]] = None
        if sync_to_remote and changed_sample_codes:
            try:
                remote_push = self.push_strain_records_to_remote(
                    {
                        "connector_id": connector_id,
                        "sample_codes": sorted(changed_sample_codes),
                    }
                )
            except Exception as exc:
                remote_push = {"ok": False, "message": str(exc)}
        return {
            "ok": True,
            "batch_id": batch_id,
            "updated_items": updated_items,
            "updated_records": updated_records,
            "label_print_payload": self.get_batch_print_payload(batch_id),
            "remote_push": remote_push,
        }

    def backfill_records_label_info(
        self,
        *,
        fields: Optional[Dict[str, str]] = None,
        only_missing: bool = True,
        scope: str = "selected",
        sample_codes: Optional[Sequence[str]] = None,
        record_ids: Optional[Sequence[str]] = None,
        item_updates: Optional[Dict[str, Dict[str, str]]] = None,
        sync_to_remote: bool = False,
        connector_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """批量或按选定记录补填打印标签所需核心字段，同步写回 records 与关联历史保藏批次。"""
        clean_scope = str(scope or "selected").strip().lower()
        if clean_scope not in {"selected", "all_batches", "all_missing"}:
            raise ValueError(f"不支持的回填范围: {scope}")
        default_patch, explicit_map = _resolve_label_info_patches(fields, item_updates)
        now_utc = _utc_now_iso()
        updated_records = 0
        updated_items = 0
        changed_record_ids: List[str] = []
        changed_item_ids: List[str] = []
        changed_batch_ids: set[str] = set()
        changed_sample_codes: set[str] = set()
        conn = self._connect()
        try:
            rec_rows = self._collect_target_records_for_backfill(
                conn,
                scope=clean_scope,
                sample_codes=sample_codes,
                record_ids=record_ids,
                explicit_map={k: ("", None) for k in explicit_map},
            )
            for r in rec_rows:
                rid = str(r["id"] or "").strip()
                code = str(r["sample_code"] or "").strip().upper()
                explicit_patch = explicit_map.get(code) or explicit_map.get(rid)
                rec_changed = False
                if default_patch and _apply_label_info_to_record_in_tx(
                    conn, record_id=rid, sample_code=code, patch=default_patch, only_missing=only_missing
                ):
                    rec_changed = True
                if explicit_patch and _apply_label_info_to_record_in_tx(
                    conn, record_id=rid, sample_code=code, patch=explicit_patch, only_missing=False
                ):
                    rec_changed = True
                if rec_changed:
                    updated_records += 1
                    changed_record_ids.append(rid)
                    changed_sample_codes.add(code)

            pbi_rows = conn.execute(
                "SELECT * FROM preservation_batch_items ORDER BY created_at ASC, rowid ASC"
            ).fetchall()
            target_code_set = {str(r["sample_code"] or "").strip().upper() for r in rec_rows if r["sample_code"]}
            target_rid_set = {str(r["id"] or "").strip() for r in rec_rows if r["id"]}
            for it in pbi_rows:
                code = str(it["sample_code"] or "").strip().upper()
                rid = str(it["record_id"] or "").strip()
                if clean_scope == "selected" and code not in target_code_set and rid not in target_rid_set:
                    continue
                explicit_patch = explicit_map.get(code) or (explicit_map.get(rid) if rid else None)
                combined_patch = _build_combined_item_patch(
                    it, default_patch, explicit_patch, only_missing=only_missing
                )
                if combined_patch and _apply_label_info_to_batch_item_in_tx(
                    conn, it, combined_patch, only_missing=False, now_utc=now_utc
                ):
                    updated_items += 1
                    changed_item_ids.append(str(it["id"]))
                    changed_batch_ids.add(str(it["batch_id"]))
                    changed_sample_codes.add(code)
            touched_targets: List[str] = []
            for bid in sorted(changed_batch_ids):
                conn.execute(
                    "UPDATE preservation_batches SET updated_at = ? WHERE id = ?",
                    (now_utc, bid),
                )
            for bid in sorted(changed_batch_ids) or [None]:
                targets = self._record_preservation_changes_in_tx(
                    conn,
                    batch_id=bid,
                )
                for target in targets:
                    if target not in touched_targets:
                        touched_targets.append(target)
            if changed_record_ids or changed_item_ids:
                targets = self._record_preservation_changes_in_tx(
                    conn,
                    record_ids=changed_record_ids,
                    item_ids=changed_item_ids,
                )
                for target in targets:
                    if target not in touched_targets:
                        touched_targets.append(target)
            conn.commit()
            if touched_targets:
                from ..cloud_db import write_hooks

                write_hooks.emit_after_commit(touched_targets)
        finally:
            conn.close()
        remote_push: Optional[Dict[str, Any]] = None
        if sync_to_remote and changed_sample_codes:
            try:
                remote_push = self.push_strain_records_to_remote(
                    {
                        "connector_id": connector_id,
                        "sample_codes": sorted(changed_sample_codes),
                    }
                )
            except Exception as exc:
                remote_push = {"ok": False, "message": str(exc)}
        return {
            "ok": True,
            "scope": clean_scope,
            "updated_records": updated_records,
            "updated_items": updated_items,
            "remote_push": remote_push,
        }

    def preview_claim_legacy_to_freezer(
        self,
        freezer_id: str,
        shelf_id: str,
        cabinet_id: str,
        *,
        genus_code: Optional[str] = None,
        rename_cabinet: bool = True,
    ) -> Dict[str, Any]:
        """只读预览属码架存量无物理坐标菌株的认领方案。"""
        conn = self._connect()
        try:
            return preview_claim_legacy_records(
                conn,
                freezer_id,
                shelf_id,
                cabinet_id,
                genus_code=genus_code,
                rename_cabinet=rename_cabinet,
            )
        finally:
            conn.close()

    def commit_claim_legacy_to_freezer(
        self,
        freezer_id: str,
        shelf_id: str,
        cabinet_id: str,
        *,
        genus_code: Optional[str] = None,
        rename_cabinet: bool = True,
    ) -> Dict[str, Any]:
        """原子将无物理坐标存量菌株认领并绑定至目标冰箱属码架。"""
        conn = self._connect()
        try:
            return commit_claim_legacy_records(
                conn,
                freezer_id,
                shelf_id,
                cabinet_id,
                genus_code=genus_code,
                rename_cabinet=rename_cabinet,
            )
        finally:
            conn.close()

    def preview_move_boxes(
        self,
        moves: Sequence[Dict[str, Any]],
        *,
        mode: str = "move",
    ) -> Dict[str, Any]:
        """只读预检单盒或多盒冻存盒挪盒及互换位置方案。"""
        conn = self._connect()
        try:
            return preview_move_boxes(conn, moves, mode=mode)
        finally:
            conn.close()

    def commit_move_boxes(
        self,
        moves: Sequence[Dict[str, Any]],
        *,
        mode: str = "move",
    ) -> Dict[str, Any]:
        """在单事务内原子执行单盒/多盒挪盒或位置互换。"""
        conn = self._connect()
        try:
            return commit_move_boxes(conn, moves, mode=mode)
        finally:
            conn.close()

    def update_remote_strain_fields(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """先向远端在线表格按主键写回非主键字段，验证成功后同步更新本地缓存记录（保留物理坐标）。"""
        sample_code = str(payload.get("sample_code") or "").strip().upper()
        raw_updates = payload.get("updates")
        if not sample_code:
            raise ValueError("菌株编号 sample_code 不能为空")
        if not isinstance(raw_updates, dict) or not raw_updates:
            raise ValueError("待更新字段 updates 不能为空")

        updates: Dict[str, str] = {
            str(k).strip(): ("" if v is None else str(v).strip())
            for k, v in raw_updates.items()
            if str(k).strip()
        }
        with _LOCAL_COMMIT_LOCK:
            conn = self._connect()
            try:
                rec = conn.execute(
                    "SELECT id, code_genus, sample_type, metadata FROM records WHERE UPPER(sample_code) = ?",
                    (sample_code,),
                ).fetchone()
                if rec is None:
                    raise KeyError(f"本地未找到菌株记录 {sample_code}")
                meta = json.loads(rec["metadata"] or "{}") if rec["metadata"] else {}
                genus_code = str(rec["code_genus"] or "").strip().upper()
                sample_type = str(rec["sample_type"] or "").strip() or (
                    "Phage" if is_phage_genus_code(genus_code) else "Bacteria"
                )
                default_sheet = "杂菌" if genus_code == "ZJ" else genus_code
                sheet_name = str(
                    payload.get("sheet_name")
                    or meta.get("remoteSheet")
                    or meta.get("sourceSheet")
                    or default_sheet
                ).strip()
                raw_row = meta.get("remoteExcelRow")
                if raw_row in (None, ""):
                    raw_row = meta.get("remoteRow")
                expected_row = int(raw_row) if isinstance(raw_row, (int, float)) or (
                    isinstance(raw_row, str) and raw_row.isdigit()
                ) else None
            finally:
                conn.close()

            connector = self._resolve_strain_connector(
                payload.get("connector_id"),
                sample_type=sample_type,
            )
            if connector is None:
                raise KeyError("未找到可用的菌毒种库在线连接器")
            writer = self._build_remote_writer(connector)
            if writer is None:
                raise ValueError(f"连接器 {connector.get('plugin_id')} 不支持远程单字段回写")
            secrets = self.pipeline.secret_store.get_secrets(connector["id"])
            remote_res = writer.update_strain_fields_remote(
                connector.get("config") or {},
                secrets,
                sheet_name=sheet_name,
                sample_code=sample_code,
                updates=updates,
                expected_excel_row=expected_row,
            )
            if not remote_res.ok:
                return {
                    "ok": False,
                    "sample_code": sample_code,
                    "remote_result": remote_res.model_dump(),
                    "message": remote_res.message,
                }

            self._apply_remote_field_updates_locally(sample_code, remote_res.details)
            self._refresh_connector_fingerprint_after_write(connector)
            return {
                "ok": True,
                "sample_code": sample_code,
                "remote_result": remote_res.model_dump(),
                "message": remote_res.message,
            }

    def _load_snapshot_baselines_for_connector(self, connector_id: str) -> Dict[str, Dict[str, str]]:
        """当历史记录尚未写入 baselineFields 时，从该连接器最近一次成功同步快照恢复字段基线。"""
        try:
            runs = self.pipeline.list_sync_runs(connector_id, limit=5)
            completed = next(
                (r for r in runs if r.get("status") == "completed" and r.get("target_type") == "strain_records"),
                None,
            )
            if completed is None:
                return {}
            snap = self.pipeline.get_sync_run_snapshot(str(completed["id"]))
            if not isinstance(snap, dict):
                return {}
            norm_rows = snap.get("normalized_rows")
            if not isinstance(norm_rows, list):
                return {}
            out: Dict[str, Dict[str, str]] = {}
            for nr in norm_rows:
                if not isinstance(nr, dict):
                    continue
                code = str(nr.get("sample_code") or "").strip().upper()
                if code:
                    out[code] = extract_strain_baseline_fields(nr)
            return out
        except Exception as exc:
            logger.debug("读取连接器 %s 历史快照基线失败（忽略）: %s", connector_id, exc)
            return {}

    def _update_local_baselines_after_batch_push(
        self,
        connector_id: str,
        records_detail: Mapping[str, Any],
    ) -> None:
        """批量推送并回读核验通过后，仅把实际写入确认的字段同步刷新到本地 baselineFields。"""
        if not records_detail:
            return
        now_iso = datetime.now().isoformat()
        conn = self._connect()
        try:
            for code, entry in records_detail.items():
                if not isinstance(entry, Mapping):
                    continue
                applied = entry.get("applied_fields") or entry.get("updated_fields")
                if not isinstance(applied, Mapping) or not applied:
                    continue
                clean_code = str(code).strip().upper()
                row = conn.execute(
                    "SELECT id, metadata FROM records WHERE UPPER(sample_code) = ?",
                    (clean_code,),
                ).fetchone()
                if row is None:
                    continue
                meta = _parse_record_meta_dict(row["metadata"])
                raw_rs = meta.get("remoteSync")
                rs: Dict[str, Any] = dict(raw_rs) if isinstance(raw_rs, dict) else {}
                raw_bf = rs.get("baselineFields")
                bf: Dict[str, str] = (
                    {str(k): str(v) for k, v in raw_bf.items()}
                    if isinstance(raw_bf, dict)
                    else {}
                )
                for hdr, val in applied.items():
                    bf[str(hdr)] = "" if val is None else str(val).strip()
                rs["connectorId"] = str(rs.get("connectorId") or connector_id)
                rs["syncedAt"] = now_iso
                rs["baselineFields"] = bf
                meta["remoteSync"] = rs
                conn.execute(
                    "UPDATE records SET metadata = ? WHERE id = ?",
                    (json.dumps(meta, ensure_ascii=False), row["id"]),
                )
            conn.commit()
        finally:
            conn.close()

    def _invoke_strain_batch_writer(
        self,
        batch_writer: Any,
        connector: Mapping[str, Any],
        batch_records: List[Dict[str, Any]],
        *,
        force_overwrite: bool,
        skip_conflicts: bool,
    ) -> RemoteWriteResult:
        secrets = self.pipeline.secret_store.get_secrets(str(connector["id"]))
        call_kwargs: Dict[str, Any] = {
            "records": batch_records,
            "verify_after_write": True,
        }
        try:
            sig = inspect.signature(batch_writer)
            if "force_overwrite" in sig.parameters:
                call_kwargs["force_overwrite"] = force_overwrite
            if "skip_conflicts" in sig.parameters:
                call_kwargs["skip_conflicts"] = skip_conflicts
        except (TypeError, ValueError):
            pass
        return cast(
            RemoteWriteResult,
            batch_writer(connector.get("config") or {}, secrets, **call_kwargs),
        )

    def _format_strain_push_response(
        self,
        connector: Dict[str, Any],
        remote_res: RemoteWriteResult,
    ) -> Dict[str, Any]:
        details = remote_res.details or {}
        is_conflict = (
            bool(details.get("conflict"))
            or str(details.get("error_code") or "") == "remote_conflict"
        )
        remote_newer_list = list(details.get("remote_newer_skipped") or [])
        remote_newer_cnt = int(details.get("remote_newer_skipped_count") or len(remote_newer_list))
        safe_push_cnt = int(details.get("safe_push_count") or 0)
        if is_conflict:
            conflict_list = list(details.get("conflicts") or [])
            return {
                "ok": False,
                "verified": False,
                "conflict": True,
                "error_code": "remote_conflict",
                "conflicts": conflict_list,
                "conflict_count": int(details.get("conflict_count") or len(conflict_list)),
                "remote_newer_skipped": remote_newer_list,
                "remote_newer_skipped_count": remote_newer_cnt,
                "safe_push_count": safe_push_cnt,
                "pushed_count": 0,
                "failed_count": len(remote_res.failed_codes),
                "failed_codes": list(remote_res.failed_codes),
                "remote_result": remote_res.model_dump(),
                "message": remote_res.message,
                "records": details.get("records") or {},
            }

        if remote_res.ok:
            self._refresh_connector_fingerprint_after_write(connector)
            if remote_res.verified and isinstance(details.get("records"), Mapping):
                self._update_local_baselines_after_batch_push(
                    str(connector["id"]), details["records"]
                )
        changed_count = int(details.get("changed_count", len(remote_res.synced_codes)) or 0)
        unchanged_count = int(details.get("unchanged_count", 0) or 0)
        checked_count = int(details.get("checked_count", len(remote_res.synced_codes)) or 0)
        return {
            "ok": bool(remote_res.ok),
            "verified": bool(remote_res.verified),
            "conflict": False,
            "conflicts": list(details.get("conflicts") or []),
            "conflict_count": int(details.get("conflict_count") or 0),
            "remote_newer_skipped": remote_newer_list,
            "remote_newer_skipped_count": remote_newer_cnt,
            "safe_push_count": safe_push_cnt,
            "pushed_count": changed_count,
            "changed_count": changed_count,
            "unchanged_count": unchanged_count,
            "checked_count": checked_count,
            "failed_count": len(remote_res.failed_codes),
            "failed_codes": list(remote_res.failed_codes),
            "remote_result": remote_res.model_dump(),
            "message": remote_res.message,
            "records": details.get("records") or {},
        }

    def push_strain_records_to_remote(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """按主键批量三方比对并回写本地菌株/噬菌体台账字段到在线表格（冲突默认拦截防覆盖）。"""
        connector_id = payload.get("connector_id")
        force_overwrite = bool(payload.get("force_overwrite"))
        skip_conflicts = bool(payload.get("skip_conflicts"))
        connector = self._resolve_strain_connector(connector_id)
        if connector is None:
            raise KeyError("未找到可用的菌毒株库在线连接器")
        writer = self._build_remote_writer(connector)
        if writer is None:
            raise ValueError(f"连接器 {connector.get('plugin_id')} 不支持台账批量回写")
        batch_writer = getattr(writer, "update_strain_fields_batch_remote", None)
        if not callable(batch_writer):
            raise ValueError("当前连接器写入器不支持批量回写")

        requested_codes = {
            str(code).strip().upper()
            for code in (payload.get("sample_codes") or [])
            if str(code).strip()
        }
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM records WHERE sample_code IS NOT NULL AND TRIM(sample_code) <> ''"
            ).fetchall()
            rule_rows = conn.execute(
                "SELECT genus_code, sheet_name FROM biobank_genus_rules"
            ).fetchall()
        finally:
            conn.close()
        genus_sheet_map = {
            str(r["genus_code"] or "").strip().upper(): str(r["sheet_name"] or "").strip()
            for r in rule_rows
            if str(r["genus_code"] or "").strip() and str(r["sheet_name"] or "").strip()
        }
        # 连接器只负责自己工作簿内的分表，避免把另一类台账的记录误推给缺少分表的连接器。
        known_sheet_names = {
            str(name).strip()
            for name in self._load_known_remote_sheet_names(connector)
            if str(name).strip()
        }
        connector_name = str(connector.get("name") or "")
        connector_name_lower = connector_name.lower()
        connector_scope = ""
        if "噬菌体" in connector_name or "phage" in connector_name_lower:
            connector_scope = "viral"
        elif "细菌" in connector_name or "菌株" in connector_name or "bacteria" in connector_name_lower:
            connector_scope = "bacterial"
        snapshot_baselines: Optional[Dict[str, Dict[str, str]]] = None

        batch_records: List[Dict[str, Any]] = []
        for row in rows:
            record = dict(row)
            code = str(record.get("sample_code") or "").strip().upper()
            if not code:
                continue
            if requested_codes and code not in requested_codes:
                continue
            meta = _parse_record_meta_dict(record.get("metadata"))
            remote_sync_raw = meta.get("remoteSync")
            remote_sync = remote_sync_raw if isinstance(remote_sync_raw, dict) else {}
            linked_connector_id = str(
                remote_sync.get("connectorId")
                or meta.get("sourceConnectorId")
                or meta.get("connectorId")
                or ""
            ).strip()
            sample_type = str(record.get("sample_type") or "").strip().lower()
            genus_code = str(record.get("code_genus") or "").strip().upper()
            is_phage = sample_type in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(
                genus_code
            )
            sheet_name = str(
                _meta_text(meta, "remoteSheet", "sourceSheet")
                or genus_sheet_map.get(genus_code)
                or ("杂菌" if genus_code == "ZJ" else genus_code)
            ).strip()
            if not sheet_name:
                continue
            if linked_connector_id and linked_connector_id != str(connector.get("id") or ""):
                continue
            if (
                not linked_connector_id
                and known_sheet_names
                and sheet_name not in known_sheet_names
            ):
                continue
            if not linked_connector_id and connector_scope:
                if (connector_scope == "viral") != is_phage:
                    continue
            updates: Dict[str, str] = {}
            species_text = _meta_text(meta, "speciesCn", "species_cn") or str(
                record.get("species") or ""
            ).strip()
            origin_text = (
                _meta_text(meta, "rawOrigin", "raw_origin")
                or str(record.get("country") or record.get("source") or "").strip()
            )
            common_updates = {
                "species": species_text,
                "position": str(record.get("position") or "").strip(),
                "storage_date": _meta_text(meta, "storageDate", "storage_date")
                or str(record.get("collection_date") or "").strip(),
                "source_flag": _meta_text(meta, "sourceFlag", "source_flag"),
                "is_verified": _meta_text(
                    meta, "isVerified", "is_verified", "is_verified_flag"
                ),
                "is_sequenced": _meta_text(
                    meta, "isSequenced", "is_sequenced", "is_sequenced_flag"
                ),
                "originalCode": _meta_text(meta, "originalCode", "original_code")
                or str(record.get("strain") or "").strip(),
            }
            if is_phage:
                common_updates.update(
                    {
                        "source": origin_text,
                        "phageOriginalCode": _meta_text(
                            meta, "phageOriginalCode", "phage_original_code"
                        )
                        or str(record.get("strain") or "").strip(),
                        "initialHostCode": _meta_text(
                            meta, "initialHostCode", "initial_host_code"
                        ),
                        "optimalHostCode": _meta_text(
                            meta,
                            "optimalHostCode",
                            "optimal_host_code",
                            "hostStrain",
                            "host_strain",
                        )
                        or str(record.get("host") or "").strip(),
                        "growthTemp": _meta_text(meta, "growthTemp", "growth_temp"),
                        "maxTiter": _meta_text(meta, "maxTiter", "max_titer"),
                        "storageTiter": _meta_text(
                            meta,
                            "storageTiter",
                            "storage_titer",
                            "stockTiter",
                            "stock_titer",
                            "titer",
                            "potency",
                        ),
                        "optimalMedium": _meta_text(
                            meta, "optimalMedium", "optimal_medium"
                        ),
                        "lifestyle": _meta_text(meta, "lifestyle"),
                        "hasDepolymeraseHalo": _meta_text(
                            meta, "hasDepolymeraseHalo", "has_depolymerase_halo"
                        ),
                        "isBaseFormula": _meta_text(
                            meta, "isBaseFormula", "is_base_formula"
                        ),
                    }
                )
            else:
                common_updates.update(
                    {
                        "source": origin_text,
                        "hostSample": _meta_text(
                            meta,
                            "hostSample",
                            "host_sample",
                            "hostStrain",
                            "host_strain",
                        )
                        or str(record.get("host") or "").strip(),
                        "virulenceGenes": _meta_text(
                            meta, "virulenceGenes", "virulence_genes"
                        ),
                        "growthTemp": _meta_text(meta, "growthTemp", "growth_temp"),
                        "selectivePlate1": _meta_text(
                            meta, "selectivePlate1", "selective_plate_1"
                        ),
                        "selectivePlate2": _meta_text(
                            meta, "selectivePlate2", "selective_plate_2"
                        ),
                        "oxidaseTest": _meta_text(meta, "oxidaseTest", "oxidase_test"),
                        "catalaseTest": _meta_text(
                            meta, "catalaseTest", "catalase_test"
                        ),
                        "isAmplificationHost": _meta_text(
                            meta, "isAmplificationHost", "is_amplification_host"
                        ),
                        "canBeLysed": _meta_text(meta, "canBeLysed", "can_be_lysed"),
                        "lyticPhageIds": _meta_text(
                            meta, "lyticPhageIds", "lytic_phage_ids"
                        ),
                        "commercialProductLysisTest": _meta_text(
                            meta,
                            "commercialProductLysisTest",
                            "commercial_product_lysis_test",
                        ),
                    }
                )
            for key, value in common_updates.items():
                if value:
                    updates[key] = value
            raw_expected_row = _meta_text(
                meta, "remoteExcelRow", "remoteRow", "remote_row"
            )
            expected_row = (
                int(raw_expected_row)
                if isinstance(raw_expected_row, int)
                or (isinstance(raw_expected_row, str) and raw_expected_row.isdigit())
                else None
            )
            baseline_fields = read_baseline_fields_from_meta(meta)
            if baseline_fields is None:
                if snapshot_baselines is None:
                    snapshot_baselines = self._load_snapshot_baselines_for_connector(
                        str(connector["id"])
                    )
                baseline_fields = snapshot_baselines.get(code)
            batch_records.append(
                {
                    "sample_code": code,
                    "sheet_name": sheet_name,
                    "updates": updates,
                    "expected_excel_row": expected_row,
                    "baseline_fields": baseline_fields,
                }
            )

        if not batch_records:
            return {
                "ok": True,
                "conflict": False,
                "pushed_count": 0,
                "failed_count": 0,
                "message": "当前连接器没有可回写的台账记录。",
            }
        remote_res = self._invoke_strain_batch_writer(
            batch_writer,
            connector,
            batch_records,
            force_overwrite=force_overwrite,
            skip_conflicts=skip_conflicts,
        )
        return self._format_strain_push_response(connector, remote_res)

    def _apply_remote_field_updates_locally(
        self,
        sample_code: str,
        details: Dict[str, Any],
    ) -> None:
        updated_fields = details.get("updated_fields")
        if not isinstance(updated_fields, dict):
            updated_fields = {}
        excel_row = details.get("excel_row")
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM records WHERE UPPER(sample_code) = ?",
                (sample_code,),
            ).fetchone()
            if row is None:
                return
            record = dict(row)
            meta = json.loads(record["metadata"] or "{}") if record["metadata"] else {}
            if excel_row:
                meta["remoteExcelRow"] = int(excel_row)
                meta["remoteRow"] = int(excel_row)
            sample_type = str(record.get("sample_type") or "").strip().lower()
            is_phage = sample_type in {"phage", "bacteriophage", "噬菌体"} or is_phage_genus_code(
                str(record.get("code_genus") or "")
            )
            col_updates = _merge_remote_headers_into_record(
                meta,
                updated_fields,
                is_phage=is_phage,
            )

            old_map = {str(record["id"]): record}
            conn.execute(
                """
                UPDATE records
                SET species = ?, source = ?, host = ?, country = ?, collection_date = ?,
                    position = ?, strain = ?, metadata = ?
                WHERE id = ?
                """,
                (
                    col_updates.get("species", record["species"]),
                    col_updates.get("source", record["source"]),
                    col_updates.get("host", record["host"]),
                    col_updates.get("country", record["country"]),
                    col_updates.get("collection_date", record["collection_date"]),
                    col_updates.get("position", record["position"]),
                    col_updates.get("strain", record["strain"]),
                    json.dumps(meta, ensure_ascii=False),
                    record["id"],
                ),
            )
            new_row = conn.execute("SELECT * FROM records WHERE id = ?", (row["id"],)).fetchone()
            touched_targets: List[str] = []
            if new_row is not None:
                from ..cloud_db import write_hooks

                touched_targets = write_hooks.record_samples_upsert_in_tx(
                    conn,
                    old_rows_by_id=old_map,
                    new_rows=[dict(new_row)],
                )
            conn.commit()
            if touched_targets:
                from ..cloud_db import write_hooks

                write_hooks.emit_after_commit(touched_targets)
        finally:
            conn.close()

    def _load_delete_context(
        self,
        record_ids: Sequence[str],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        cleaned_ids: List[str] = []
        seen: set[str] = set()
        for rid in record_ids:
            val = str(rid or "").strip()
            if val and val not in seen:
                seen.add(val)
                cleaned_ids.append(val)
        if not cleaned_ids:
            return [], {}

        conn = self._connect()
        try:
            records: List[Dict[str, Any]] = []
            chunk_size = 400
            for idx in range(0, len(cleaned_ids), chunk_size):
                chunk = cleaned_ids[idx : idx + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT id, sample_code, code_genus, metadata FROM records WHERE id IN ({placeholders})",
                    chunk,
                ).fetchall()
                for row in rows:
                    records.append(
                        {
                            "id": str(row["id"]),
                            "sample_code": str(row["sample_code"] or "").strip().upper(),
                            "code_genus": str(row["code_genus"] or "").strip().upper(),
                            "metadata": _parse_record_meta_dict(row["metadata"]),
                        }
                    )
            rule_rows = conn.execute(
                "SELECT genus_code, sheet_name FROM biobank_genus_rules"
            ).fetchall()
            genus_sheet_map = {
                str(r["genus_code"] or "").strip().upper(): str(r["sheet_name"] or "").strip()
                for r in rule_rows
                if str(r["genus_code"] or "").strip() and str(r["sheet_name"] or "").strip()
            }
            return records, genus_sheet_map
        finally:
            conn.close()

    def _partition_delete_targets(
        self,
        records: List[Dict[str, Any]],
        genus_sheet_map: Dict[str, str],
        *,
        sync_remote: bool,
    ) -> Tuple[List[str], Dict[str, Tuple[Dict[str, Any], List[Dict[str, Any]]]]]:
        if not sync_remote:
            return [r["id"] for r in records], {}

        connectors = self.pipeline.list_connectors()
        connectors_by_id = {str(c["id"]): c for c in connectors}
        td_connectors = [
            c
            for c in connectors
            if c.get("enabled")
            and c.get("target_type") == "strain_records"
            and c.get("plugin_id") == "tencent_docs_browser"
        ]
        default_bac_connector = next((c for c in td_connectors if not _connector_looks_like_phage(c)), None)
        default_phage_connector = next((c for c in td_connectors if _connector_looks_like_phage(c)), None)
        fallback_td_connector = td_connectors[0] if td_connectors else None

        pure_local_ids: List[str] = []
        remote_groups: Dict[str, Tuple[Dict[str, Any], List[Dict[str, Any]]]] = {}

        for rec in records:
            sample_code = rec["sample_code"]
            if not sample_code:
                pure_local_ids.append(rec["id"])
                continue

            connector_id, sheet_name, remote_row_index = _extract_delete_remote_meta(
                rec["metadata"],
                sample_code,
                rec["code_genus"],
                genus_sheet_map,
            )
            target_connector: Optional[Dict[str, Any]] = None
            if connector_id and connector_id in connectors_by_id:
                cand = connectors_by_id[connector_id]
                if cand.get("plugin_id") == "tencent_docs_browser" and cand.get("enabled"):
                    target_connector = cand
            elif sheet_name:
                is_phage_rec = is_phage_genus_code(rec["code_genus"]) or is_phage_genus_code(sample_code[:4])
                if is_phage_rec:
                    target_connector = default_phage_connector or fallback_td_connector
                else:
                    target_connector = default_bac_connector or fallback_td_connector

            if target_connector is None:
                pure_local_ids.append(rec["id"])
                continue

            cid = str(target_connector["id"])
            if cid not in remote_groups:
                remote_groups[cid] = (target_connector, [])
            remote_groups[cid][1].append(
                {
                    "record_id": rec["id"],
                    "sample_code": sample_code,
                    "code_genus": rec["code_genus"],
                    "sheet_name": sheet_name,
                    "remote_row_index": remote_row_index,
                }
            )
        return pure_local_ids, remote_groups

    def _execute_remote_clear_groups(
        self,
        remote_groups: Dict[str, Tuple[Dict[str, Any], List[Dict[str, Any]]]],
        scoped_sheets: Optional[Sequence[str]],
    ) -> Tuple[List[str], List[str], List[str], List[Dict[str, Any]], List[Dict[str, Any]]]:
        remote_deletable_ids: List[str] = []
        cleared_codes: List[str] = []
        skipped_codes: List[str] = []
        failed_remote: List[Dict[str, Any]] = []
        refreshed_connectors: List[Dict[str, Any]] = []

        for connector, items in remote_groups.values():
            writer = self._build_remote_writer(connector) or TencentDocsBrowserWriter()
            try:
                clear_res = writer.clear_strain_rows_remote(
                    connector.get("config") or {},
                    items,
                    scoped_sheets=scoped_sheets,
                )
            except Exception as exc:
                logger.error("远端清理连接器 %s 异常: %s", connector.get("id"), exc)
                for item in items:
                    failed_remote.append(
                        {
                            "sample_code": item["sample_code"],
                            "sheet_name": item["sheet_name"],
                            "reason": f"远端清理执行异常: {exc}",
                        }
                    )
                continue

            grp_cleared = [str(c).strip().upper() for c in clear_res.get("cleared_codes") or [] if str(c).strip()]
            grp_skipped = [str(c).strip().upper() for c in clear_res.get("skipped_not_found") or [] if str(c).strip()]
            grp_failed = [f for f in (clear_res.get("failed") or []) if isinstance(f, dict)]
            cleared_codes.extend(grp_cleared)
            skipped_codes.extend(grp_skipped)
            failed_remote.extend(grp_failed)

            ok_codes = set(grp_cleared) | set(grp_skipped)
            failed_codes = {
                str(f.get("sample_code") or "").strip().upper()
                for f in grp_failed
                if str(f.get("sample_code") or "").strip()
            }
            for item in items:
                code = item["sample_code"]
                if code in ok_codes and code not in failed_codes:
                    remote_deletable_ids.append(item["record_id"])
            if grp_cleared:
                refreshed_connectors.append(connector)

        return (
            remote_deletable_ids,
            cleared_codes,
            skipped_codes,
            failed_remote,
            refreshed_connectors,
        )

    def _delete_local_records_and_sequences(self, deletable_ids: List[str]) -> bool:
        db_mgr = StrainDBManager(self.db_path)
        try:
            deleted_ok = db_mgr.delete_records_batch(deletable_ids)
        finally:
            db_mgr.cleanup()
        if not deleted_ok:
            return False

        for sample_id in deletable_ids:
            try:
                self.sequence_db.delete_sequences_by_sample(sample_id)
            except Exception as exc:
                logger.warning("清理样本 %s 关联 16S 序列失败: %s", sample_id, exc)
        return True

    def delete_strain_records_with_remote(
        self,
        record_ids: Sequence[str],
        *,
        sync_remote: bool = True,
        scoped_sheets: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """先按主键清空远端表格行（保留位置列），确认后再级联删除本地台账与 16S 序列。"""
        with _LOCAL_COMMIT_LOCK:
            records, genus_sheet_map = self._load_delete_context(record_ids)
            if not records:
                return {
                    "success": True,
                    "partial": False,
                    "deleted_count": 0,
                    "deleted_ids": [],
                    "remote_cleared_codes": [],
                    "remote_skipped_codes": [],
                    "failed_remote": [],
                    "message": "未找到匹配的本地菌株记录，无需删除。",
                }

            pure_local_ids, remote_groups = self._partition_delete_targets(
                records,
                genus_sheet_map,
                sync_remote=sync_remote,
            )

            remote_deletable_ids: List[str] = []
            cleared_codes: List[str] = []
            skipped_codes: List[str] = []
            failed_remote: List[Dict[str, Any]] = []
            refreshed_connectors: List[Dict[str, Any]] = []
            if remote_groups:
                (
                    remote_deletable_ids,
                    cleared_codes,
                    skipped_codes,
                    failed_remote,
                    refreshed_connectors,
                ) = self._execute_remote_clear_groups(remote_groups, scoped_sheets)

            deletable_ids = list(dict.fromkeys([*pure_local_ids, *remote_deletable_ids]))
            if remote_groups and not deletable_ids:
                reason_summary = "; ".join(
                    f"{f.get('sample_code') or '?'}: {f.get('reason') or '清理失败'}"
                    for f in failed_remote[:3]
                )
                return {
                    "success": False,
                    "partial": False,
                    "deleted_count": 0,
                    "deleted_ids": [],
                    "remote_cleared_codes": [],
                    "remote_skipped_codes": skipped_codes,
                    "failed_remote": failed_remote,
                    "message": (
                        f"远端在线表格清理失败，已保留本地记录以防同步复活: {reason_summary}"
                        if reason_summary
                        else "远端在线表格清理失败，已保留本地记录以防同步复活"
                    ),
                }

            if deletable_ids:
                local_ok = self._delete_local_records_and_sequences(deletable_ids)
                if not local_ok:
                    return {
                        "success": False,
                        "partial": False,
                        "deleted_count": 0,
                        "deleted_ids": [],
                        "remote_cleared_codes": cleared_codes,
                        "remote_skipped_codes": skipped_codes,
                        "failed_remote": failed_remote,
                        "message": "本地数据库删除失败，请检查数据库状态。",
                    }
                for conn_obj in refreshed_connectors:
                    self._refresh_connector_fingerprint_after_write(conn_obj)

            partial = bool(failed_remote)
            msg = (
                f"已删除 {len(deletable_ids)} 条本地记录，但有 {len(failed_remote)} 条远端清理失败并已保留本地记录以防同步复活。"
                if partial
                else f"已删除 {len(deletable_ids)} 条菌株记录。"
            )
            return {
                "success": True,
                "partial": partial,
                "deleted_count": len(deletable_ids),
                "deleted_ids": deletable_ids,
                "remote_cleared_codes": cleared_codes,
                "remote_skipped_codes": skipped_codes,
                "failed_remote": failed_remote,
                "message": msg,
            }
