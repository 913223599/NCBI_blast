# -*- coding: utf-8 -*-
"""
Phase 2A 云端同步行校验、清洗与本地 SQLite 存量数据映射器。

职责边界：
- 提供确定性 UUIDv5 生成器（孔位占用、配型明细、分析联动）；
- 对照 schema_registry 剔除虚拟生成列与非法冗余键，阻断 TMP- 临时编号与 >= 4 MiB 超限行；
- 对细菌 WGS / 超 2 MiB 序列自动降级置空正文并补算 SHA-256 与序列长度，拦截本机盘符 URI；
- 只读读取本地 strain.db / sequences.db 并映射为符合云端 DDL 物理列的字典列表。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from src.backend.services.cloud_db.schema_registry import (
    SYNC_TABLE_REGISTRY,
    get_tables_for_profile,
)

logger = logging.getLogger(__name__)

SEQUENCE_INLINE_MAX_BYTES = 2 * 1024 * 1024
ROW_PAYLOAD_MAX_BYTES = 4 * 1024 * 1024
TEMP_CODE_PREFIX = "TMP-"

_CLOUD_DB_NAMESPACE = uuid.UUID("7f3c9d10-8a4e-4b2f-9e6a-1c2d3e4f5a6b")

_ALLOWED_STORAGE_URI_PREFIXES: Tuple[str, ...] = (
    "r2://",
    "s3://",
    "oss://",
    "cos://",
    "https://",
    "http://",
    "smb://",
    "nas://",
    "biobank://",
)

_VIRTUAL_GENERATED_COLUMNS: frozenset[str] = frozenset(
    {
        "active_sample_code",
        "active_slot_key",
        "active_external_row_key",
        "active_link_key",
    }
)

_WGS_SEQ_TYPES: frozenset[str] = frozenset(
    {
        "WGS",
        "WHOLEGENOME",
        "WHOLE_GENOME",
        "全基因组",
    }
)

_PHAGE_BUILTIN_GENUS_CODES: frozenset[str] = frozenset(
    {
        "BDPA",
        "CGPE",
        "DCPE",
        "HJPV",
        "JDPP",
        "KLPK",
        "LQPS",
        "NMPC",
        "PTPS",
        "QDPA",
        "SMPS",
        "SSPH",
        "YBPB",
        "ZHPS",
        "LDPP",
        "YLPE",
        "RQPL",
        "XWPS",
        "CQPE",
        "ADPE",
    }
)

_BACTERIAL_BUILTIN_GENUS_CODES: frozenset[str] = frozenset(
    {
        "BDBA",
        "CGBE",
        "DCBE",
        "HJBV",
        "JDBP",
        "KLBK",
        "LQBS",
        "NMBC",
        "PTBS",
        "QDBA",
        "SMBS",
        "SSBH",
        "YBBB",
        "ZHBS",
        "LDBP",
        "YLBE",
        "RQBL",
        "XWBS",
        "CQBE",
        "ADBE",
        "ZJ",
    }
)

_COL_DEF_RE = re.compile(r"^`([A-Za-z0-9_]+)`\s+")
_GEN_COL_RE = re.compile(
    r"\b(?:GENERATED\s+ALWAYS\s+AS|VIRTUAL|STORED)\b",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:\b|T|\s)")
_RANGE_SUFFIX_RE = re.compile(r"(\d{1,3})\s*[~-]\s*(\d{1,3})$")
_DRIVE_OR_ABS_RE = re.compile(r"^(?:[A-Za-z]:[/\\]|/|\\\\|file://)", re.IGNORECASE)
_PHAGE_CODE_RE = re.compile(r"^[A-Z]{2}P[A-Z]$")
_SAMPLE_CODE_PHAGE_PREFIX_RE = re.compile(r"^[A-Z]{2}P[A-Z]\d+")

_PHYSICAL_COLUMNS_CACHE: Dict[Tuple[str, str], Tuple[str, ...]] = {}


def make_slot_occupancy_id(sample_id: str, box_id: str, slot_number: int) -> str:
    """按 (sample_id, box_id, slot_number) 三元组生成确定性 UUIDv5。"""
    key = f"slot:{str(sample_id).strip()}:{str(box_id).strip()}:{int(slot_number)}"
    return str(uuid.uuid5(_CLOUD_DB_NAMESPACE, key))


def make_assay_id(external_row_key: str) -> str:
    """按 external_row_key 生成确定性 UUIDv5。"""
    key = f"assay:{str(external_row_key).strip()}"
    return str(uuid.uuid5(_CLOUD_DB_NAMESPACE, key))


def resolve_assay_cloud_id(row: Mapping[str, Any]) -> str:
    """优先返回已锚定的不可变 cloud_sync_id；否则按 external_row_key / id 推导兼容主键。"""
    anchored = str(row.get("cloud_sync_id") or "").strip()
    if anchored:
        return anchored
    ext_key = str(row.get("external_row_key") or "").strip()
    if ext_key:
        return make_assay_id(ext_key)
    return str(row.get("id") or "").strip()


def make_analysis_link_id(sample_id: str, module: str, task_id: str) -> str:
    """按 (sample_id, module, task_id) 三元组生成确定性 UUIDv5。"""
    key = f"analysis_link:{str(sample_id).strip()}:{str(module).strip()}:{str(task_id).strip()}"
    return str(uuid.uuid5(_CLOUD_DB_NAMESPACE, key))


def is_temp_sample_code(sample_code: str) -> bool:
    """大小写不敏感检查样本编号是否以 TMP- 临时前缀开头。"""
    return str(sample_code or "").strip().upper().startswith(TEMP_CODE_PREFIX)


def sanitize_storage_uri(raw_uri: str) -> str:
    """仅放行共享对象存储/网络协议前缀，拦截本地盘符与 file:// 路径。"""
    cleaned = str(raw_uri or "").strip()
    if not cleaned:
        return ""
    if _DRIVE_OR_ABS_RE.match(cleaned):
        return ""
    lowered = cleaned.lower()
    for prefix in _ALLOWED_STORAGE_URI_PREFIXES:
        if lowered.startswith(prefix) and len(cleaned) > len(prefix):
            return cleaned
    return ""


def _value_utf8_bytes(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (bytes, bytearray)):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, (dict, list)):
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    return len(str(value).encode("utf-8"))


def estimate_row_utf8_bytes(row: Dict[str, Any]) -> int:
    """累加整行字段键与值的 UTF-8 实际字节数。"""
    total = 0
    for key, val in row.items():
        total += len(str(key).encode("utf-8"))
        total += _value_utf8_bytes(val)
    return total


def _get_physical_columns(db_target: str, table_name: str) -> Optional[Tuple[str, ...]]:
    key = (db_target, table_name)
    if key in _PHYSICAL_COLUMNS_CACHE:
        return _PHYSICAL_COLUMNS_CACHE[key]
    if key not in SYNC_TABLE_REGISTRY:
        return None
    for spec in get_tables_for_profile(db_target):
        if spec.name != table_name or not spec.sync_enabled:
            continue
        cols: List[str] = []
        for raw_line in spec.ddl.splitlines():
            line = raw_line.strip()
            match = _COL_DEF_RE.match(line)
            if not match:
                continue
            col_name = match.group(1)
            if col_name in _VIRTUAL_GENERATED_COLUMNS or _GEN_COL_RE.search(line):
                continue
            cols.append(col_name)
        result = tuple(cols)
        _PHYSICAL_COLUMNS_CACHE[key] = result
        return result
    return None


def _compute_sequence_length(seq_text: str) -> int:
    lines = [
        line.strip()
        for line in seq_text.splitlines()
        if line.strip() and not line.lstrip().startswith(">")
    ]
    joined = "".join(lines) if lines else seq_text
    return len(re.sub(r"\s+", "", joined))


def _is_wgs_seq_type(raw_seq_type: Any) -> bool:
    raw = str(raw_seq_type or "").strip()
    if not raw:
        return False
    compact = re.sub(r"[\s\-]+", "_", raw).upper()
    no_sep = re.sub(r"[\s_\-]+", "", raw).upper()
    return compact in _WGS_SEQ_TYPES or no_sep in _WGS_SEQ_TYPES


def is_sequence_degraded(
    raw_row: Dict[str, Any],
    normalized_row: Optional[Dict[str, Any]],
) -> bool:
    """判断序列记录是否在归一化阶段因 WGS 或超 2 MiB 发生正文降级。"""
    if normalized_row is None:
        return False
    raw_seq = raw_row.get("sequence_text")
    has_raw = raw_seq is not None and str(raw_seq) != ""
    return has_raw and normalized_row.get("sequence_text") is None


def _normalize_sequence_row(db_target: str, normalized: Dict[str, Any]) -> None:
    if "storage_uri" in normalized:
        normalized["storage_uri"] = sanitize_storage_uri(str(normalized.get("storage_uri") or ""))

    raw_seq = normalized.get("sequence_text")
    if raw_seq is None:
        return
    seq_text = str(raw_seq)
    if not seq_text:
        return

    seq_bytes = len(seq_text.encode("utf-8"))
    if not str(normalized.get("seq_sha256") or "").strip():
        normalized["seq_sha256"] = hashlib.sha256(seq_text.encode("utf-8")).hexdigest()

    cur_len = normalized.get("seq_len")
    if cur_len is None or int(cur_len or 0) <= 0:
        normalized["seq_len"] = _compute_sequence_length(seq_text)

    must_degrade = seq_bytes > SEQUENCE_INLINE_MAX_BYTES or (
        db_target == "bacterial" and _is_wgs_seq_type(normalized.get("seq_type"))
    )
    if must_degrade:
        normalized["sequence_text"] = None


def validate_and_normalize_row(
    db_target: str,
    table_name: str,
    row: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """按云端 DDL 与安全红线校验、裁剪并规范化单条待同步行。"""
    target = str(db_target or "").strip().lower()
    table = str(table_name or "").strip()

    try:
        physical_cols = _get_physical_columns(target, table)
    except ValueError:
        physical_cols = None

    if physical_cols is None:
        return None, {
            "error_code": "invalid_sync_table",
            "conflict_type": "invalid_table",
            "message": f"非法的云端同步表: {target}.{table}",
        }

    physical_set = set(physical_cols)
    normalized: Dict[str, Any] = {
        k: v for k, v in row.items() if k in physical_set and k not in _VIRTUAL_GENERATED_COLUMNS
    }

    if table in ("bacterial_samples", "viral_samples"):
        sample_code = str(normalized.get("sample_code") or "").strip()
        if is_temp_sample_code(sample_code):
            return None, {
                "error_code": "temp_sample_code_blocked",
                "conflict_type": "temp_sample_code",
                "message": f"检测到离线临时编号 {sample_code}，请先转正或人工确认后再推送云端。",
            }

    if table in ("bacterial_sequences", "viral_sequences"):
        _normalize_sequence_row(target, normalized)
    elif table == "biobank_attachments" and "storage_uri" in normalized:
        normalized["storage_uri"] = sanitize_storage_uri(str(normalized.get("storage_uri") or ""))

    actual_bytes = estimate_row_utf8_bytes(normalized)
    if actual_bytes >= ROW_PAYLOAD_MAX_BYTES:
        return None, {
            "error_code": "row_payload_too_large",
            "conflict_type": "payload_too_large",
            "actual_bytes": actual_bytes,
            "limit_bytes": ROW_PAYLOAD_MAX_BYTES,
            "message": f"同步行数据体积 ({actual_bytes} 字节) 超过上限 ({ROW_PAYLOAD_MAX_BYTES} 字节)，已阻断推送。",
        }

    return normalized, None


# ─── 本地 SQLite 只读存量抽取与字段映射 ────────────────────────────


def _open_readonly_sqlite(db_path: Path) -> Optional[sqlite3.Connection]:
    if not db_path.exists():
        return None
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _list_tables(conn: sqlite3.Connection) -> Set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(r["name"]) for r in rows}


def _row_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {k: row[k] for k in row.keys()}


def _parse_json_dict(raw_val: Any) -> Dict[str, Any]:
    if isinstance(raw_val, dict):
        return raw_val
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            loaded = json.loads(raw_val)
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError as exc:
            logger.debug("解析本地 JSON 字典失败: %s", exc)
    return {}


def _normalize_date_str(raw_val: Any) -> Optional[str]:
    text = str(raw_val or "").strip()
    if not text:
        return None
    match = _DATE_RE.match(text)
    if not match:
        return None
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if 1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
        return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def _is_viral_genus_rule(row: Dict[str, Any]) -> bool:
    code = str(row.get("genus_code") or "").strip().upper()
    if code in _PHAGE_BUILTIN_GENUS_CODES:
        return True
    if code in _BACTERIAL_BUILTIN_GENUS_CODES:
        return False
    combined = " ".join(
        str(row.get(k) or "") for k in ("sheet_name", "notes", "genus_cn", "genus_latin")
    ).lower()
    if any(tok in combined for tok in ("phage", "viral", "噬菌体", "病毒")):
        return True
    return bool(_PHAGE_CODE_RE.match(code))


def _classify_record_target(row: Dict[str, Any]) -> Optional[str]:
    code_cat = str(row.get("code_category") or "").strip().upper()
    if code_cat == "B":
        return "bacterial"
    if code_cat in ("P", "V"):
        return "viral"
    sample_type = str(row.get("sample_type") or "").strip().lower()
    if sample_type in ("bacteria", "bacterium", "细菌"):
        return "bacterial"
    if sample_type in ("phage", "bacteriophage", "virus", "viral", "噬菌体", "病毒"):
        return "viral"
    return None


def _extract_box_and_slots(
    raw_box_id: Any,
    raw_position: Any,
    meta: Dict[str, Any],
) -> Tuple[str, List[int]]:
    box_id = str(raw_box_id or meta.get("boxCode") or "").strip()
    pos_text = str(raw_position or "").strip()

    if not box_id and pos_text:
        m_box = re.match(r"^([A-Za-z0-9]+-[A-Za-z]{2})-(?:\d.*)$", pos_text)
        if m_box:
            box_id = m_box.group(1)

    nums: List[int] = []
    raw_slots = meta.get("tubeSlots") or meta.get("tube_slots")
    if isinstance(raw_slots, list) and raw_slots:
        for item in raw_slots:
            text = str(item or "").strip()
            if text.isdigit():
                val = int(text)
                if 1 <= val <= 100 and val not in nums:
                    nums.append(val)
        if nums:
            return box_id, nums

    if not pos_text:
        return box_id, []

    m_range = _RANGE_SUFFIX_RE.search(pos_text)
    if m_range:
        start, end = int(m_range.group(1)), int(m_range.group(2))
        if 1 <= start <= end <= 100 and (end - start) <= 20:
            return box_id, list(range(start, end + 1))

    # 兼容 "61,62,63" 或 "QDBA-AE-61,62,63"
    tail = pos_text
    if "," in pos_text and "-" in pos_text:
        tail = pos_text.rsplit("-", 1)[-1]
    if "," in tail:
        for part in tail.split(","):
            token = part.strip()
            if token.isdigit():
                val = int(token)
                if 1 <= val <= 100 and val not in nums:
                    nums.append(val)
        if nums:
            return box_id, nums

    m_single = re.search(r"(?:^|-)(\d{1,3})$", pos_text)
    if m_single:
        val = int(m_single.group(1))
        if 1 <= val <= 100:
            return box_id, [val]

    return box_id, []


def _to_json_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, str):
        return val if val.strip() else None
    return json.dumps(val, ensure_ascii=False, separators=(",", ":"))


def _compact_json_str(raw: Any, fallback: str = "[]") -> str:
    if raw is None:
        return fallback
    if not isinstance(raw, str):
        return json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
    text = raw.strip()
    if not text:
        return fallback
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return raw
    return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))


_SPARSIFY_ALLOWED_EMPTY_KEYS: frozenset[str] = frozenset({"row", "col", "label", "occupied"})


def _is_empty_position_placeholder(pos: Any) -> bool:
    if not isinstance(pos, dict):
        return False
    if pos.get("occupied") or pos.get("sampleId"):
        return False
    return set(pos.keys()).issubset(_SPARSIFY_ALLOWED_EMPTY_KEYS)


def _walk_freezer_boxes(structure_obj: Any) -> List[Dict[str, Any]]:
    boxes: List[Dict[str, Any]] = []
    if not isinstance(structure_obj, list):
        return boxes
    for shelf in structure_obj:
        if not isinstance(shelf, dict):
            continue
        for cab in shelf.get("cabinets") or []:
            if not isinstance(cab, dict):
                continue
            for drw in cab.get("drawers") or []:
                if not isinstance(drw, dict):
                    continue
                for box in drw.get("boxes") or []:
                    if isinstance(box, dict):
                        boxes.append(box)
    return boxes


def compact_freezer_structure_json(raw: Any) -> str:
    """对冰箱五级拓扑中的纯空孔位占位符做无损可逆稀疏化，显著压缩上云载荷。"""
    if raw is None:
        return "[]"
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return str(raw)
    if not isinstance(parsed, list):
        return _compact_json_str(parsed, "[]")

    cloned = json.loads(json.dumps(parsed, ensure_ascii=False))
    for box in _walk_freezer_boxes(cloned):
        positions = box.get("positions")
        if not isinstance(positions, list) or not positions:
            continue
        box["positions"] = [
            pos for pos in positions if not _is_empty_position_placeholder(pos)
        ]
        box["positions_sparse"] = True
    return json.dumps(cloned, ensure_ascii=False, separators=(",", ":"))


def expand_freezer_structure_json(raw: Any) -> str:
    """将带 positions_sparse 标记的云端冰箱结构无损还原为完整孔位数组（供 Phase 2B 拉回使用）。"""
    if raw is None:
        return "[]"
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return str(raw)
    if not isinstance(parsed, list):
        return json.dumps(parsed, ensure_ascii=False)

    cloned = json.loads(json.dumps(parsed, ensure_ascii=False))
    for box in _walk_freezer_boxes(cloned):
        if not box.pop("positions_sparse", False):
            continue
        rows_cnt = max(1, int(box.get("rows") or 10))
        cols_cnt = max(1, int(box.get("cols") or 10))
        existing_map: Dict[str, Dict[str, Any]] = {}
        for pos in box.get("positions") or []:
            if isinstance(pos, dict) and pos.get("label"):
                existing_map[str(pos["label"])] = pos
        full_positions: List[Dict[str, Any]] = []
        total = rows_cnt * cols_cnt
        for idx in range(1, total + 1):
            label = f"{idx:02d}"
            if label in existing_map:
                full_positions.append(existing_map[label])
            else:
                full_positions.append(
                    {
                        "row": (idx - 1) // cols_cnt,
                        "col": ((idx - 1) % cols_cnt) + 1,
                        "label": label,
                        "occupied": False,
                    }
                )
        box["positions"] = full_positions
    return json.dumps(cloned, ensure_ascii=False, separators=(",", ":"))


def _to_int_flag(val: Any, default: int = 1) -> int:
    return default if val is None else int(val)


def _sanitize_rel_path(raw_path: Any) -> str:
    text = str(raw_path or "").strip()
    if not text:
        return ""
    if not _DRIVE_OR_ABS_RE.match(text):
        return text.replace("\\", "/")
    norm = text.replace("\\", "/")
    idx = norm.lower().find("/storage/")
    if idx >= 0:
        return norm[idx + 1 :]
    return ""


def _resolve_viral_host_fields(
    meta: Dict[str, Any],
    bacterial_code_to_id: Dict[str, str],
    bacterial_id_to_code: Dict[str, str],
) -> Tuple[str, Optional[str], str]:
    """仅当命中细菌主表正式 sample_code 或 id 时写入 host_strain_code/id；非标准原编号落入 initial_host_code。"""
    initial_host = str(meta.get("initialHostCode") or "").strip()
    raw_host_id = str(meta.get("hostStrainId") or "").strip()
    raw_cand = str(
        meta.get("hostStrainCode") or meta.get("optimalHostCode") or meta.get("hostStrain") or ""
    ).strip()

    if raw_host_id and raw_host_id in bacterial_id_to_code:
        formal_code = bacterial_id_to_code[raw_host_id]
        if formal_code:
            return formal_code, raw_host_id, initial_host

    if raw_cand and raw_cand in bacterial_code_to_id:
        return raw_cand, bacterial_code_to_id[raw_cand], initial_host

    if not initial_host and raw_cand:
        initial_host = raw_cand
    return "", None, initial_host


def _map_sample_row(
    target: str,
    rec: Dict[str, Any],
    meta: Dict[str, Any],
    box_id: str,
    slots: List[int],
    *,
    bacterial_code_to_id: Optional[Dict[str, str]] = None,
    bacterial_id_to_code: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    added_at = rec.get("added_at") or ""
    passage = rec.get("code_passage")
    raw_passage_label = (
        meta.get("passageLabel")
        or meta.get("passageNumber")
        or meta.get("passage")
        or ""
    )
    passage_label = str(raw_passage_label).strip()
    if passage_label.isdigit():
        passage_label = f"P{passage_label}"
    if not passage_label and passage is not None:
        passage_label = f"P{passage}"
    storage_date = _normalize_date_str(meta.get("storageDate") or rec.get("collection_date"))
    tube_slots_json = json.dumps([str(n) for n in slots], ensure_ascii=False) if slots else None

    base: Dict[str, Any] = {
        "id": rec["id"],
        "sample_code": rec.get("sample_code") or "",
        "code_source": rec.get("code_source") or meta.get("sourceFlag") or "-",
        "code_category": rec.get("code_category") or ("B" if target == "bacterial" else "P"),
        "code_genus": rec.get("code_genus") or meta.get("genusCode") or "",
        "code_species": rec.get("code_species") or "",
        "code_serial": int(rec.get("code_serial") or 0),
        "code_passage": int(passage) if passage is not None else None,
        "passage_label": passage_label,
        "name": rec.get("name") or "",
        "original_code": str(meta.get("originalCode") or rec.get("strain") or ""),
        "accession": rec.get("accession") or "",
        "species": rec.get("species") or "",
        "species_cn": str(meta.get("speciesCn") or ""),
        "species_latin": str(meta.get("speciesLatin") or ""),
        "sample_type": rec.get("sample_type") or ("Bacteria" if target == "bacterial" else "Phage"),
        "sequence_type": rec.get("sequence_type") or "",
        "country": rec.get("country") or "",
        "source": rec.get("source") or "",
        "host": rec.get("host") or "",
        "raw_origin": str(meta.get("rawOrigin") or ""),
        "source_channel": str(meta.get("sourceChannel") or ""),
        "collection_date": rec.get("collection_date") or "",
        "storage_date": storage_date,
        "box_id": box_id,
        "position": rec.get("position") or "",
        "slot_start": min(slots) if slots else None,
        "slot_end": max(slots) if slots else None,
        "tube_count": len(slots) if slots else int(meta.get("tubeCount") or 3),
        "tube_slots_json": tube_slots_json,
        "freezer_id": rec.get("freezer_id"),
        "shelf_id": rec.get("shelf_id"),
        "cabinet_id": rec.get("cabinet_id"),
        "drawer_id": rec.get("drawer_id"),
        "physical_box_id": meta.get("physicalBoxId"),
        "growth_temp": str(meta.get("growthTemp") or ""),
        "is_verified_flag": str(meta.get("isVerified") or ""),
        "is_sequenced_flag": str(meta.get("isSequenced") or ""),
        "notes": meta.get("notes"),
        "remote_record_id": str(meta.get("remoteRecordId") or ""),
        "source_sheet": str(meta.get("sourceSheet") or ""),
        "remote_sheet": str(meta.get("remoteSheet") or meta.get("sourceSheet") or ""),
        "remote_excel_row": (
            int(meta["remoteRow"])
            if meta.get("remoteRow")
            else (int(meta["remoteExcelRow"]) if meta.get("remoteExcelRow") else None)
        ),
        "remote_sync_json": _to_json_str(meta.get("remoteSync")),
        "extra_meta_json": _to_json_str(meta) if meta else None,
        "added_at": added_at,
        "updated_by": str(meta.get("updatedBy") or ""),
        "sync_version": 1,
        "created_at": added_at,
        "updated_at": added_at,
        "deleted_at": None,
    }

    if target == "bacterial":
        base.update(
            {
                "host_sample": str(meta.get("hostSample") or ""),
                "virulence_genes": str(meta.get("virulenceGenes") or ""),
                "selective_plate_1": str(meta.get("selectivePlate1") or ""),
                "selective_plate_2": str(meta.get("selectivePlate2") or ""),
                "oxidase_test": str(meta.get("oxidaseTest") or ""),
                "catalase_test": str(meta.get("catalaseTest") or ""),
                "is_amplification_host": str(meta.get("isAmplificationHost") or ""),
                "can_be_lysed": str(meta.get("canBeLysed") or ""),
                "lytic_phage_ids": str(meta.get("lyticPhageIds") or ""),
                "commercial_product_lysis_test": str(meta.get("commercialProductLysisTest") or ""),
            }
        )
    else:
        resolved_host_code, resolved_host_id, resolved_initial_host = _resolve_viral_host_fields(
            meta,
            bacterial_code_to_id or {},
            bacterial_id_to_code or {},
        )
        base.update(
            {
                "phage_original_code": str(meta.get("phageOriginalCode") or ""),
                "initial_host_code": resolved_initial_host,
                "optimal_host_code": str(meta.get("optimalHostCode") or ""),
                "host_strain_code": resolved_host_code,
                "host_strain_id": resolved_host_id,
                "max_titer": str(meta.get("maxTiter") or ""),
                "storage_titer": str(meta.get("storageTiter") or meta.get("titer") or ""),
                "optimal_medium": str(meta.get("optimalMedium") or ""),
                "lifestyle": str(meta.get("lifestyle") or ""),
                "has_depolymerase_halo": str(meta.get("hasDepolymeraseHalo") or ""),
                "is_base_formula": str(meta.get("isBaseFormula") or ""),
            }
        )
    return base


def _classify_item_target(
    item: Dict[str, Any],
    sample_targets: Dict[str, str],
) -> str:
    rec_id = str(item.get("record_id") or "").strip()
    if rec_id and rec_id in sample_targets:
        return sample_targets[rec_id]
    if _is_viral_genus_rule(
        {
            "genus_code": item.get("genus_code"),
            "sheet_name": item.get("sheet_name"),
            "notes": "",
            "genus_cn": "",
            "genus_latin": "",
        }
    ):
        return "viral"
    sample_code = str(item.get("sample_code") or "").strip().upper()
    if _SAMPLE_CODE_PHAGE_PREFIX_RE.match(sample_code):
        return "viral"
    return "bacterial"


def _extract_freezers(
    conn: sqlite3.Connection,
    tables: Set[str],
) -> List[Dict[str, Any]]:
    if "freezers" not in tables:
        return []
    out: List[Dict[str, Any]] = []
    for raw in conn.execute("SELECT * FROM freezers").fetchall():
        r = _row_dict(raw)
        out.append(
            {
                "id": r["id"],
                "name": r.get("name") or "",
                "model": r.get("model") or "",
                "location": r.get("location") or "",
                "structure_json": compact_freezer_structure_json(r.get("structure")),
                "sync_version": 1,
                "created_at": r.get("created_at") or "",
                "updated_at": r.get("updated_at") or r.get("created_at") or "",
                "deleted_at": None,
            }
        )
    return out


def _extract_genus_rules(
    conn: sqlite3.Connection,
    tables: Set[str],
    target: str,
) -> List[Dict[str, Any]]:
    if "biobank_genus_rules" not in tables:
        return []
    out: List[Dict[str, Any]] = []
    for raw in conn.execute("SELECT * FROM biobank_genus_rules").fetchall():
        r = _row_dict(raw)
        is_viral = _is_viral_genus_rule(r)
        if (target == "viral" and not is_viral) or (target == "bacterial" and is_viral):
            continue
        out.append(
            {
                "genus_code": r["genus_code"],
                "genus_cn": r.get("genus_cn") or "",
                "genus_latin": r.get("genus_latin") or "",
                "sheet_name": r.get("sheet_name") or "",
                "is_builtin": _to_int_flag(r.get("is_builtin"), 1),
                "notes": r.get("notes") or "",
                "sync_version": 1,
                "created_at": r.get("created_at") or "",
                "updated_at": r.get("updated_at") or r.get("created_at") or "",
                "deleted_at": None,
            }
        )
    return out


def _extract_samples_and_slots(
    conn: sqlite3.Connection,
    tables: Set[str],
    target: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str], Dict[str, str]]:
    sample_targets: Dict[str, str] = {}
    sample_codes: Dict[str, str] = {}
    samples_out: List[Dict[str, Any]] = []
    slots_out: List[Dict[str, Any]] = []

    if "records" not in tables:
        return samples_out, slots_out, sample_targets, sample_codes

    all_recs = [_row_dict(raw) for raw in conn.execute("SELECT * FROM records").fetchall()]
    bacterial_code_to_id: Dict[str, str] = {}
    bacterial_id_to_code: Dict[str, str] = {}

    for rec in all_recs:
        rec_id = str(rec["id"])
        rec_target = _classify_record_target(rec)
        scode = str(rec.get("sample_code") or "").strip()
        if rec_target is not None:
            sample_targets[rec_id] = rec_target
        sample_codes[rec_id] = scode
        if rec_target == "bacterial" and scode:
            bacterial_code_to_id[scode] = rec_id
            bacterial_id_to_code[rec_id] = scode

    for rec in all_recs:
        rec_id = str(rec["id"])
        if sample_targets.get(rec_id) != target:
            continue

        meta = _parse_json_dict(rec.get("metadata"))
        box_id, slots = _extract_box_and_slots(rec.get("box_id"), rec.get("position"), meta)
        samples_out.append(
            _map_sample_row(
                target,
                rec,
                meta,
                box_id,
                slots,
                bacterial_code_to_id=bacterial_code_to_id,
                bacterial_id_to_code=bacterial_id_to_code,
            )
        )

        if box_id and slots:
            ts = rec.get("added_at") or ""
            for slot_num in slots:
                slots_out.append(
                    {
                        "id": make_slot_occupancy_id(rec_id, box_id, slot_num),
                        "sample_id": rec_id,
                        "sample_code": str(rec.get("sample_code") or ""),
                        "box_id": box_id,
                        "slot_number": slot_num,
                        "sync_version": 1,
                        "created_at": ts,
                        "updated_at": ts,
                        "deleted_at": None,
                    }
                )
    return samples_out, slots_out, sample_targets, sample_codes


def _extract_sample_batches(
    conn: sqlite3.Connection,
    tables: Set[str],
    target: str,
    sample_targets: Dict[str, str],
) -> List[Dict[str, Any]]:
    if "sample_batches" not in tables:
        return []
    default_unit = "CFU/mL" if target == "bacterial" else "PFU/mL"
    default_temp = "-80℃" if target == "bacterial" else "4℃"
    out: List[Dict[str, Any]] = []
    for raw in conn.execute("SELECT * FROM sample_batches").fetchall():
        r = _row_dict(raw)
        if sample_targets.get(str(r.get("sample_id") or "")) != target:
            continue
        out.append(
            {
                "id": r["id"],
                "sample_id": r["sample_id"],
                "batch_code": r.get("batch_code") or "",
                "passage_number": int(r.get("passage_number") or 0),
                "initial_titer": r.get("initial_titer"),
                "current_titer": r.get("current_titer"),
                "titer_unit": r.get("titer_unit") or default_unit,
                "volume_ul": r.get("volume_ul"),
                "storage_temp": r.get("storage_temp") or default_temp,
                "measured_at": r.get("measured_at") or "",
                "expires_at": r.get("expires_at") or "",
                "notes": r.get("notes"),
                "sync_version": 1,
                "created_at": r.get("created_at") or "",
                "updated_at": r.get("updated_at") or r.get("created_at") or "",
                "deleted_at": None,
            }
        )
    return out


def _extract_preservation(
    conn: sqlite3.Connection,
    tables: Set[str],
    target: str,
    sample_targets: Dict[str, str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    items_out: List[Dict[str, Any]] = []
    batch_targets: Dict[str, Set[str]] = {}

    if "preservation_batch_items" in tables:
        for raw in conn.execute("SELECT * FROM preservation_batch_items").fetchall():
            r = _row_dict(raw)
            item_target = _classify_item_target(r, sample_targets)
            batch_id = str(r.get("batch_id") or "")
            batch_targets.setdefault(batch_id, set()).add(item_target)
            if item_target != target:
                continue
            items_out.append(
                {
                    "id": r["id"],
                    "batch_id": batch_id,
                    "record_id": r.get("record_id"),
                    "sample_code": r.get("sample_code") or "",
                    "source_flag": r.get("source_flag") or "-",
                    "genus_code": r.get("genus_code") or "",
                    "sheet_name": r.get("sheet_name") or "",
                    "serial_number": int(r.get("serial_number") or 0),
                    "species_cn": r.get("species_cn") or "",
                    "species_latin": r.get("species_latin") or "",
                    "box_id": r.get("box_id") or "",
                    "position": r.get("position") or "",
                    "target_excel_row": r.get("target_excel_row"),
                    "is_gap_fill": int(r.get("is_gap_fill") or 0),
                    "storage_date": r.get("storage_date") or "",
                    "original_code": r.get("original_code") or "",
                    "country": r.get("country") or "",
                    "source": r.get("source") or "",
                    "host": r.get("host") or "",
                    "metadata_json": _to_json_str(r.get("metadata_json")),
                    "local_status": r.get("local_status") or "pending",
                    "remote_status": r.get("remote_status") or "pending",
                    "print_status": r.get("print_status") or "pending",
                    "error_message": r.get("error_message"),
                    "sync_version": 1,
                    "created_at": r.get("created_at") or "",
                    "updated_at": r.get("updated_at") or r.get("created_at") or "",
                    "deleted_at": None,
                }
            )

    batches_out: List[Dict[str, Any]] = []
    if "preservation_batches" in tables:
        for raw in conn.execute("SELECT * FROM preservation_batches").fetchall():
            r = _row_dict(raw)
            bid = str(r["id"])
            owners = batch_targets.get(bid)
            if owners is None:
                if target != "bacterial":
                    continue
            elif target not in owners:
                continue
            batches_out.append(
                {
                    "id": bid,
                    "device_id": "",
                    "connector_id": r.get("connector_id"),
                    "source_module": r.get("source_module") or "",
                    "status": r.get("status") or "",
                    "total_items": int(r.get("total_items") or 0),
                    "synced_items": int(r.get("synced_items") or 0),
                    "failed_items": int(r.get("failed_items") or 0),
                    "print_status": r.get("print_status") or "pending",
                    "remote_error": r.get("remote_error"),
                    "tsv_by_sheet_json": r.get("tsv_by_sheet_json"),
                    "sync_version": 1,
                    "created_at": r.get("created_at") or "",
                    "updated_at": r.get("updated_at") or r.get("created_at") or "",
                    "deleted_at": None,
                }
            )
    return batches_out, items_out


def _extract_analysis_links(
    conn: sqlite3.Connection,
    tables: Set[str],
    target: str,
    sample_targets: Dict[str, str],
    sample_codes: Dict[str, str],
) -> List[Dict[str, Any]]:
    if "sample_analysis_links" not in tables:
        return []
    out: List[Dict[str, Any]] = []
    for raw in conn.execute("SELECT * FROM sample_analysis_links").fetchall():
        r = _row_dict(raw)
        sid = str(r.get("sample_id") or "")
        if sample_targets.get(sid) != target:
            continue
        module = str(r.get("module") or "")
        task_id = str(r.get("task_id") or "")
        out.append(
            {
                "id": make_analysis_link_id(sid, module, task_id),
                "sample_id": sid,
                "sample_code": sample_codes.get(sid, ""),
                "module": module,
                "task_id": task_id,
                "task_name": r.get("task_name") or "",
                "status": r.get("status") or "",
                "summary_json": _to_json_str(r.get("summary_json")),
                "result_rel_path": _sanitize_rel_path(r.get("result_path")),
                "sync_version": 1,
                "created_at": r.get("created_at") or "",
                "updated_at": r.get("updated_at") or r.get("created_at") or "",
                "deleted_at": None,
            }
        )
    return out


def _extract_attachments(
    conn: sqlite3.Connection,
    tables: Set[str],
    target: str,
    sample_targets: Dict[str, str],
) -> List[Dict[str, Any]]:
    if "biobank_attachments" not in tables:
        return []
    out: List[Dict[str, Any]] = []
    for raw in conn.execute("SELECT * FROM biobank_attachments").fetchall():
        r = _row_dict(raw)
        etype = str(r.get("entity_type") or "").strip().lower()
        eid = str(r.get("entity_id") or "")
        if etype == "sample":
            if sample_targets.get(eid) != target:
                continue
        elif etype in ("panel", "assay"):
            if target != "viral":
                continue
        else:
            continue

        created_at = r.get("created_at") or ""
        out.append(
            {
                "id": r["id"],
                "entity_type": etype,
                "entity_id": eid,
                "file_name": r.get("file_name") or "",
                "file_ext": r.get("file_ext") or "",
                "mime_type": r.get("mime_type") or "",
                "size_bytes": int(r.get("size_bytes") or 0),
                "sha256": r.get("sha256") or "",
                "relative_path": _sanitize_rel_path(r.get("relative_path")),
                "storage_uri": sanitize_storage_uri(str(r.get("storage_uri") or "")),
                "notes": r.get("notes"),
                "sync_version": 1,
                "created_at": created_at,
                "updated_at": created_at,
                "deleted_at": None,
            }
        )
    return out


def _extract_viral_matching(
    conn: sqlite3.Connection,
    tables: Set[str],
    sample_codes: Dict[str, str],
) -> Tuple[
    List[Dict[str, Any]],
    List[Dict[str, Any]],
    List[Dict[str, Any]],
    List[Dict[str, Any]],
    List[Dict[str, Any]],
]:
    panels: List[Dict[str, Any]] = []
    if "matching_panels" in tables:
        for raw in conn.execute("SELECT * FROM matching_panels").fetchall():
            r = _row_dict(raw)
            panels.append(
                {
                    "id": r["id"],
                    "name": r.get("name") or "",
                    "description": r.get("description"),
                    "assay_method": r.get("assay_method") or "spot",
                    "default_metric": r.get("default_metric") or "lysis_score",
                    "default_conditions_json": _to_json_str(r.get("default_conditions_json")),
                    "connector_id": r.get("connector_id"),
                    "last_synced_at": r.get("last_synced_at"),
                    "is_local_archived": _to_int_flag(r.get("is_local_archived"), 1),
                    "experiment_code": r.get("experiment_code"),
                    "dish_shape": r.get("dish_shape") or "square",
                    "plate_capacity": int(r.get("plate_capacity") or 36),
                    "layout_json": _to_json_str(r.get("layout_json")),
                    "fill_order": r.get("fill_order") or "row",
                    "axis": r.get("axis") or "host_per_plate",
                    "replicate_count": int(r.get("replicate_count") or 1),
                    "status": r.get("status") or "draft",
                    "operator": r.get("operator"),
                    "assay_date": r.get("assay_date"),
                    "sync_version": 1,
                    "created_at": r.get("created_at") or "",
                    "updated_at": r.get("updated_at") or r.get("created_at") or "",
                    "deleted_at": None,
                }
            )

    valid_panel_ids = {str(p["id"]) for p in panels}
    has_panels_table = "matching_panels" in tables

    plates: List[Dict[str, Any]] = []
    valid_plate_ids: set[str] = set()
    if "matching_plates" in tables:
        for raw in conn.execute("SELECT * FROM matching_plates").fetchall():
            r = _row_dict(raw)
            plate_panel_id = str(r.get("panel_id") or "")
            if has_panels_table and plate_panel_id not in valid_panel_ids:
                continue
            valid_plate_ids.add(str(r["id"]))
            plates.append(
                {
                    "id": r["id"],
                    "panel_id": plate_panel_id,
                    "plate_no": r.get("plate_no") or "",
                    "host_strain_id": r.get("host_strain_id"),
                    "host_name": r.get("host_name") or "",
                    "host_species": r.get("host_species"),
                    "block_index": int(r.get("block_index") or 1),
                    "replicate_index": int(r.get("replicate_index") or 1),
                    "capacity": int(r.get("capacity") or 36),
                    "layout_json": _to_json_str(r.get("layout_json")),
                    "orientation_json": _to_json_str(r.get("orientation_json")),
                    "status": r.get("status") or "designed",
                    "spotted_at": r.get("spotted_at"),
                    "read_at": r.get("read_at"),
                    "notes": r.get("notes"),
                    "layout_locked": _to_int_flag(r.get("layout_locked"), 0),
                    "sync_version": 1,
                    "created_at": r.get("created_at") or "",
                    "updated_at": r.get("updated_at") or r.get("created_at") or "",
                    "deleted_at": None,
                }
            )

    wells: List[Dict[str, Any]] = []
    has_plates_table = "matching_plates" in tables
    if "matching_plate_wells" in tables:
        for raw in conn.execute("SELECT * FROM matching_plate_wells").fetchall():
            r = _row_dict(raw)
            well_plate_id = str(r.get("plate_id") or "")
            if has_plates_table and well_plate_id not in valid_plate_ids:
                continue
            wells.append(
                {
                    "id": r["id"],
                    "plate_id": well_plate_id,
                    "well_label": r.get("well_label") or "",
                    "well_index": int(r.get("well_index") or 0),
                    "row": r.get("row"),
                    "col": r.get("col"),
                    "pos_x": float(r.get("pos_x") or 0.0),
                    "pos_y": float(r.get("pos_y") or 0.0),
                    "phage_sample_id": r.get("phage_sample_id"),
                    "phage_name": r.get("phage_name"),
                    "well_status": r.get("well_status") or "normal",
                    "notes": r.get("notes"),
                    "sync_version": 1,
                    "created_at": r.get("created_at") or "",
                    "updated_at": r.get("updated_at") or r.get("created_at") or "",
                    "deleted_at": None,
                }
            )

    assays: List[Dict[str, Any]] = []
    curves: List[Dict[str, Any]] = []
    split_curves_by_local_id: Dict[str, str] = {}
    if "phage_assay_curves" in tables:
        for crow in conn.execute("SELECT assay_id, od_curve_json FROM phage_assay_curves").fetchall():
            local_aid = str(crow["assay_id"] or "").strip()
            curve_txt = crow["od_curve_json"]
            if local_aid and isinstance(curve_txt, str) and curve_txt.strip():
                split_curves_by_local_id[local_aid] = curve_txt

    if "phage_host_assays" in tables:
        for raw in conn.execute("SELECT * FROM phage_host_assays").fetchall():
            r = _row_dict(raw)
            ext_key = str(r.get("external_row_key") or "").strip()
            assay_id = resolve_assay_cloud_id(r)
            phage_sid = str(r.get("phage_sample_id") or "")
            host_sid = r.get("host_strain_id")
            created_at = r.get("created_at") or ""
            updated_at = r.get("updated_at") or created_at

            assays.append(
                {
                    "id": assay_id,
                    "panel_id": r.get("panel_id"),
                    "plate_id": r.get("plate_id"),
                    "well_label": r.get("well_label"),
                    "phage_sample_id": phage_sid,
                    "phage_code": sample_codes.get(phage_sid, ""),
                    "phage_name": r.get("phage_name") or "",
                    "host_strain_id": host_sid,
                    "host_strain_code": sample_codes.get(str(host_sid or ""), ""),
                    "host_name": r.get("host_name") or "",
                    "host_species": r.get("host_species") or "",
                    "assay_type": r.get("assay_type") or "spot",
                    "lysis_score": int(r.get("lysis_score") or 0),
                    "spot_grade": r.get("spot_grade") or "",
                    "eop": r.get("eop"),
                    "plaque_diameter_mm": r.get("plaque_diameter_mm"),
                    "halo_diameter_mm": r.get("halo_diameter_mm"),
                    "moi": r.get("moi"),
                    "replicate_index": int(r.get("replicate_index") or 1),
                    "growth_inhibition_pct": r.get("growth_inhibition_pct"),
                    "auc_ratio": r.get("auc_ratio"),
                    "condition_json": _to_json_str(r.get("condition_json")),
                    "assay_date": r.get("assay_date") or "",
                    "assay_date_parsed": _normalize_date_str(r.get("assay_date")),
                    "operator": r.get("operator") or "",
                    "notes": r.get("notes"),
                    "source_type": r.get("source_type") or "manual",
                    "source_connector_id": r.get("source_connector_id"),
                    "external_row_key": ext_key or None,
                    "is_verified": _to_int_flag(r.get("is_verified"), 1),
                    "synced_at": r.get("synced_at"),
                    "sync_version": 1,
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "deleted_at": None,
                }
            )

            raw_curve = split_curves_by_local_id.get(str(r.get("id") or "").strip()) or r.get("od_curve_json")
            if isinstance(raw_curve, str) and raw_curve.strip():
                try:
                    parsed = json.loads(raw_curve)
                    if parsed not in (None, {}, []):
                        curves.append(
                            {
                                "assay_id": assay_id,
                                "od_curve_json": raw_curve,
                                "sync_version": 1,
                                "created_at": created_at,
                                "updated_at": updated_at,
                                "deleted_at": None,
                            }
                        )
                except json.JSONDecodeError as exc:
                    logger.debug("跳过无效 od_curve_json (assay=%s): %s", assay_id, exc)

    return panels, plates, wells, assays, curves


def _extract_sequences(
    seq_db_path: Optional[Path | str],
    target: str,
    sample_targets: Dict[str, str],
) -> List[Dict[str, Any]]:
    if seq_db_path is None:
        return []
    conn = _open_readonly_sqlite(Path(seq_db_path))
    if conn is None:
        return []
    try:
        tables = _list_tables(conn)
        if "sequences" not in tables:
            return []
        out: List[Dict[str, Any]] = []
        default_seq_type = "16S" if target == "bacterial" else "Genome"
        for raw in conn.execute("SELECT * FROM sequences").fetchall():
            r = _row_dict(raw)
            sid = str(r.get("sample_id") or "")
            sample_code = str(r.get("sample_code") or "")
            owner = sample_targets.get(sid)
            if owner is None and sample_code:
                owner = "viral" if _SAMPLE_CODE_PHAGE_PREFIX_RE.match(sample_code.upper()) else "bacterial"
            if owner != target:
                continue

            meta = _parse_json_dict(r.get("metadata"))
            seq_text = r.get("sequence")
            raw_uri = str(meta.get("storage_uri") or meta.get("storageUri") or "")
            sha256_val = str(meta.get("seq_sha256") or meta.get("seqSha256") or "")
            if not sha256_val and seq_text:
                sha256_val = hashlib.sha256(str(seq_text).encode("utf-8")).hexdigest()
            added_at = r.get("added_at") or ""
            created_at = r.get("created_at") or added_at

            out.append(
                {
                    "id": r["id"],
                    "sample_id": sid,
                    "sample_code": sample_code,
                    "seq_type": r.get("seq_type") or default_seq_type,
                    "title": r.get("title") or "",
                    "sequence_text": seq_text,
                    "seq_len": int(r.get("seq_len") or 0),
                    "gc_content": r.get("gc_content"),
                    "seq_sha256": sha256_val,
                    "storage_uri": sanitize_storage_uri(raw_uri),
                    "metadata_json": _to_json_str(meta) if meta else None,
                    "sync_version": 1,
                    "added_at": added_at,
                    "created_at": created_at,
                    "updated_at": created_at,
                    "deleted_at": None,
                }
            )
        return out
    finally:
        conn.close()


def extract_local_rows_for_target(
    db_target: str,
    *,
    strain_db_path: Path | str,
    sequences_db_path: Optional[Path | str] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """只读读取本地 SQLite 库并映射为指定目标库（bacterial / viral）的全部同步表行。"""
    target = str(db_target or "").strip().lower()
    specs = get_tables_for_profile(target)
    result: Dict[str, List[Dict[str, Any]]] = {
        spec.name: [] for spec in specs if spec.sync_enabled
    }

    strain_conn = _open_readonly_sqlite(Path(strain_db_path))
    if strain_conn is None:
        return result

    with closing(strain_conn):
        tables = _list_tables(strain_conn)
        samples_out, slots_out, sample_targets, sample_codes = _extract_samples_and_slots(
            strain_conn, tables, target
        )
        batches_out, items_out = _extract_preservation(
            strain_conn, tables, target, sample_targets
        )

        result["freezers"] = _extract_freezers(strain_conn, tables)
        result["sample_slot_occupancies"] = slots_out
        result["preservation_batches"] = batches_out
        result["preservation_batch_items"] = items_out
        result["sample_analysis_links"] = _extract_analysis_links(
            strain_conn, tables, target, sample_targets, sample_codes
        )
        result["biobank_attachments"] = _extract_attachments(
            strain_conn, tables, target, sample_targets
        )

        seq_rows = _extract_sequences(sequences_db_path, target, sample_targets)
        sample_batches = _extract_sample_batches(strain_conn, tables, target, sample_targets)

        if target == "bacterial":
            result["bacterial_genus_rules"] = _extract_genus_rules(strain_conn, tables, target)
            result["bacterial_samples"] = samples_out
            result["bacterial_sequences"] = seq_rows
            result["bacterial_sample_batches"] = sample_batches
        else:
            result["viral_genus_rules"] = _extract_genus_rules(strain_conn, tables, target)
            result["viral_samples"] = samples_out
            result["viral_sequences"] = seq_rows
            result["viral_sample_batches"] = sample_batches
            panels, plates, wells, assays, curves = _extract_viral_matching(strain_conn, tables, sample_codes)
            result["matching_panels"] = panels
            result["matching_plates"] = plates
            result["matching_plate_wells"] = wells
            result["phage_host_assays"] = assays
            result["phage_assay_curves"] = curves

    return result
