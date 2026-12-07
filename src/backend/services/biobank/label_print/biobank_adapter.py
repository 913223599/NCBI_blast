# -*- coding: utf-8 -*-
"""
菌毒种库与保藏入库载荷适配器：
将 `biobank.label_print.v1` 保藏载荷、台账 records 行与 Zebra 标签数据双向打通，
并实现 `preservation_allocator.LabelPrinterAdapter` 协议。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Sequence, Tuple

from ..freezer_binding import extract_logical_box_code, parse_tube_slot_labels
from ..preservation_allocator import LabelPrinterAdapter

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_TAIL_RE = re.compile(r"^(.+?[\u4e00-\u9fff])[\s(/|·-]+([A-Za-z][A-Za-z0-9.\-\s]+)\)?$")
_PAREN_PAIR_RE = re.compile(r"^([^(（]+)[(（]([^)）]+)[)）]$")


def split_species_cn_latin(
    species: str = "",
    species_cn: str = "",
    species_latin: str = "",
) -> Tuple[str, str]:
    """智能拆分中文种名与拉丁学名；已显式提供时优先保留。"""
    cn = str(species_cn or "").strip()
    latin = str(species_latin or "").strip()
    raw = str(species or "").strip()
    if cn and latin:
        return cn, latin
    if not raw:
        return cn, latin

    if not cn and not latin:
        m_paren = _PAREN_PAIR_RE.match(raw)
        if m_paren:
            left = m_paren.group(1).strip()
            right = m_paren.group(2).strip()
            if _CJK_RE.search(left) and not _CJK_RE.search(right):
                return left, right
            if _CJK_RE.search(right) and not _CJK_RE.search(left):
                return right, left

        m_tail = _LATIN_TAIL_RE.match(raw)
        if m_tail:
            return m_tail.group(1).strip(), m_tail.group(2).strip()

        if _CJK_RE.search(raw):
            return raw, ""
        return raw, ""

    if not cn:
        cn = raw
    if not latin and not _CJK_RE.search(raw) and raw != cn:
        latin = raw
    return cn, latin


def _parse_metadata_dict(raw_meta: Any) -> Dict[str, Any]:
    if isinstance(raw_meta, dict):
        return dict(raw_meta)
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            loaded = json.loads(raw_meta)
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError:
            return {}
    return {}


def _format_single_tube_location(box_code: str, position: str, slot: str) -> str:
    clean_slot = str(slot or "").strip()
    clean_box = str(box_code or "").strip()
    if clean_box and clean_slot:
        if clean_slot.upper().startswith(clean_box.upper()):
            return clean_slot
        return f"{clean_box}-{clean_slot}"
    return clean_slot or position or clean_box


def _build_phage_subtitle(
    *,
    host: str,
    titer: str,
    phage_original_code: str,
    species_latin: str,
) -> str:
    if host and titer:
        return f"H:{host} T:{titer}"
    if host:
        return f"宿主:{host}"
    if titer:
        return f"效价:{titer}"
    if phage_original_code:
        return phage_original_code
    return species_latin


_PLAIN_NUMERIC_TITER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$")
_PASSAGE_PREFIX_RE = re.compile(r"^[pP](\d+)$")
_SCI_TITER_TEXT_RE = re.compile(
    r"^([+-]?\d+(?:\.\d+)?)\s*(?:[x×*]\s*10\s*(?:\^|\*\*)?|[eE])\s*([+-]?\d+)$"
)
_TITER_SCI_THRESHOLD = 10000.0


def format_titer_scientific(value: Any) -> str:
    """将效价数值统一格式化为科学计数法（如 8.8E+9），与前端 titerFormat.ts 保持一致。"""
    raw = str(value or "").strip()
    if not raw:
        return ""

    sci_match = _SCI_TITER_TEXT_RE.match(raw)
    if sci_match:
        mantissa_raw, exp_raw = sci_match.group(1), sci_match.group(2)
        try:
            mantissa_num = float(mantissa_raw)
            exp_int = int(exp_raw)
        except ValueError:
            return raw
        mantissa_text = f"{mantissa_num:g}"
        exp_text = f"+{exp_int}" if exp_int >= 0 else str(exp_int)
        return f"{mantissa_text}E{exp_text}"

    if not _PLAIN_NUMERIC_TITER_RE.match(raw):
        return raw

    try:
        num = float(raw)
    except ValueError:
        return raw
    if num == 0 or abs(num) < _TITER_SCI_THRESHOLD:
        return raw

    sci_str = f"{num:.6e}"
    mantissa_part, exp_part = sci_str.split("e", 1)
    mantissa_clean = mantissa_part.rstrip("0").rstrip(".")
    exp_int = int(exp_part)
    exp_text = f"+{exp_int}" if exp_int >= 0 else str(exp_int)
    return f"{mantissa_clean}E{exp_text}"


def format_passage_label(raw_value: Any) -> str:
    """将样本代数规范化为 P1/P2 等形式；无有效代数（含库表默认 0）返回空串。"""
    raw = str(raw_value or "").strip()
    if not raw or raw in {"0", "-", "none", "None"}:
        return ""
    if raw.isdigit():
        num = int(raw)
        return f"P{num}" if num > 0 else ""
    matched = _PASSAGE_PREFIX_RE.match(raw)
    if matched:
        return f"P{int(matched.group(1))}"
    return raw


def _pick_passage_value(*candidates: Any) -> str:
    for cand in candidates:
        formatted = format_passage_label(cand)
        if formatted:
            return formatted
    return ""


def _normalize_record_type(raw_type: str, sample_code: str) -> str:
    clean = str(raw_type or "").strip()
    low = clean.lower()
    if low in {"phage", "bacteriophage", "噬菌体"}:
        return "Phage"
    code_up = sample_code.strip().upper()
    if len(code_up) >= 4 and code_up[2] == "P" and code_up[:4].isalpha():
        return "Phage"
    if low in {"bacteria", "bacterium", "细菌"}:
        return "Bacteria"
    return clean or "Bacteria"


def preservation_payload_to_label_records(
    payload: Dict[str, Any],
    *,
    expand_tubes: bool = True,
) -> List[Dict[str, Any]]:
    """
    将 `biobank.label_print.v1` 保藏载荷转换为标准标签打印数据流。

    当 `expand_tubes=True` 时，每株按 `tube_slots`（通常一株三管 `['01','02','03']`）
    展开为独立管标签记录，使每个实物冻存管都拥有精确孔位 (`HJBV-AA-01` / `02` / `03`)。
    """
    jobs = payload.get("jobs") or []
    records: List[Dict[str, Any]] = []

    for job in jobs:
        if not isinstance(job, dict):
            continue
        sample_code = str(job.get("sample_code") or "").strip()
        sample_type = _normalize_record_type(str(job.get("sample_type") or ""), sample_code)
        sp_cn, sp_latin = split_species_cn_latin(
            species=str(job.get("species") or ""),
            species_cn=str(job.get("species_cn") or ""),
            species_latin=str(job.get("species_latin") or ""),
        )
        display_name = sp_cn or sp_latin or sample_code
        if sp_latin and sp_latin == display_name:
            sp_latin = ""
        position = str(job.get("position") or "").strip()
        box_code = extract_logical_box_code(position, str(job.get("box_id") or ""))
        storage_date = str(job.get("storage_date") or "").strip()
        phage_original_code = str(job.get("phage_original_code") or "").strip()
        original_code = str(job.get("original_code") or phage_original_code or "").strip()
        if not phage_original_code and sample_type == "Phage":
            phage_original_code = original_code
        initial_host = str(job.get("initial_host_code") or "").strip()
        optimal_host = str(job.get("optimal_host_code") or "").strip()
        host_val = str(job.get("host") or optimal_host or initial_host or "").strip()
        titer_val = format_titer_scientific(job.get("max_titer") or job.get("titer") or "")
        storage_medium = str(job.get("storage_medium") or "").strip()
        lifestyle = str(job.get("lifestyle") or "").strip()

        subtitle = (
            _build_phage_subtitle(
                host=host_val,
                titer=titer_val,
                phage_original_code=phage_original_code or original_code,
                species_latin=sp_latin,
            )
            if sample_type == "Phage"
            else (sp_latin or original_code)
        )
        latin_name = sp_latin or (subtitle if sample_type == "Phage" else "")
        source_flag = str(job.get("source_flag") or "-").strip() or "-"
        passage_val = _pick_passage_value(
            job.get("passage"),
            job.get("passage_number"),
            job.get("passageNumber"),
            job.get("code_passage"),
        )
        tube_slots_raw = job.get("tube_slots")
        tube_slots = (
            [str(s).strip() for s in tube_slots_raw if str(s).strip()]
            if isinstance(tube_slots_raw, list)
            else []
        )
        if not tube_slots:
            tube_slots = parse_tube_slot_labels(position)

        extra_fields = {
            "sample_type": sample_type,
            "host": host_val,
            "initial_host": initial_host,
            "optimal_host": optimal_host,
            "titer": titer_val,
            "storage_medium": storage_medium,
            "lifestyle": lifestyle,
            "phage_original_code": phage_original_code,
            "subtitle": subtitle,
        }

        if expand_tubes and tube_slots:
            total_tubes = len(tube_slots)
            for idx, slot in enumerate(tube_slots, start=1):
                tube_loc = _format_single_tube_location(box_code, position, slot)
                tube_order = f"{idx}/{total_tubes}"
                records.append(
                    {
                        "name": display_name,
                        "latin_name": latin_name,
                        "vial_id": sample_code,
                        "code": sample_code,
                        "sn": sample_code,
                        "date": storage_date,
                        "location": tube_loc,
                        "passage": passage_val,
                        "tube_order": tube_order,
                        "tube_index": idx,
                        "tube_total": total_tubes,
                        "tube_slot": slot,
                        "original_code": original_code,
                        "source_flag": source_flag,
                        "title": display_name,
                        "user": tube_loc,
                        "sample_code": sample_code,
                        "box_code": box_code,
                        **extra_fields,
                    }
                )
        else:
            loc = position or box_code
            tube_order_summary = "1/1" if len(tube_slots) <= 1 else f"{len(tube_slots)}支"
            records.append(
                {
                    "name": display_name,
                    "latin_name": latin_name,
                    "vial_id": sample_code,
                    "code": sample_code,
                    "sn": sample_code,
                    "date": storage_date,
                    "location": loc,
                    "passage": passage_val,
                    "tube_order": tube_order_summary,
                    "original_code": original_code,
                    "source_flag": source_flag,
                    "title": display_name,
                    "user": loc,
                    "sample_code": sample_code,
                    "box_code": box_code,
                    **extra_fields,
                }
            )
    return records


def strain_records_to_label_records(
    rows: Sequence[Dict[str, Any]],
    *,
    expand_tubes: bool = True,
) -> List[Dict[str, Any]]:
    """将菌毒种台账 records 行（含 SQLite/前端 camelCase 字段）映射为标准标签数据。"""
    records: List[Dict[str, Any]] = []
    for row in rows:
        meta = _parse_metadata_dict(row.get("metadata"))
        sample_code = str(
            row.get("sample_code")
            or row.get("sampleCode")
            or row.get("name")
            or row.get("accession")
            or ""
        ).strip()
        sample_type = _normalize_record_type(
            str(row.get("sample_type") or row.get("sampleType") or ""),
            sample_code,
        )
        sp_cn, sp_latin = split_species_cn_latin(
            species=str(row.get("species") or ""),
            species_cn=str(row.get("species_cn") or ""),
            species_latin=str(row.get("species_latin") or ""),
        )
        raw_name = str(row.get("name") or "").strip()
        display_name = sp_cn or (raw_name if raw_name and raw_name != sample_code else "") or sp_latin or sample_code
        if sp_latin and sp_latin == display_name:
            sp_latin = ""
        position = str(row.get("position") or meta.get("rawLocation") or "").strip()
        raw_box = str(row.get("box_id") or row.get("boxId") or meta.get("boxCode") or "").strip()
        box_code = extract_logical_box_code(position, raw_box, meta)
        storage_date = str(
            row.get("collection_date")
            or row.get("collectionDate")
            or meta.get("storageDate")
            or ""
        ).strip()
        phage_original_code = str(meta.get("phageOriginalCode") or "").strip()
        original_code = str(
            row.get("strain")
            or row.get("original_code")
            or meta.get("originalCode")
            or phage_original_code
            or ""
        ).strip()
        if not phage_original_code and sample_type == "Phage":
            phage_original_code = original_code
        initial_host = str(meta.get("initialHostCode") or "").strip()
        optimal_host = str(meta.get("optimalHostCode") or "").strip()
        host_val = str(
            optimal_host
            or row.get("host")
            or meta.get("hostStrain")
            or initial_host
            or ""
        ).strip()
        titer_val = format_titer_scientific(meta.get("maxTiter") or meta.get("titer") or meta.get("potency") or "")
        storage_medium = str(meta.get("storageMedium") or "").strip()
        lifestyle = str(meta.get("lifestyle") or "").strip()

        subtitle = (
            _build_phage_subtitle(
                host=host_val,
                titer=titer_val,
                phage_original_code=phage_original_code or original_code,
                species_latin=sp_latin,
            )
            if sample_type == "Phage"
            else (sp_latin or original_code)
        )
        latin_name = sp_latin or (subtitle if sample_type == "Phage" else "")
        source_flag = str(
            row.get("code_source")
            or row.get("codeSource")
            or meta.get("sourceFlag")
            or "-"
        ).strip() or "-"
        raw_passage = _pick_passage_value(
            meta.get("passageNumber"),
            meta.get("passage"),
            row.get("code_passage"),
            row.get("codePassage"),
        )

        extra_fields = {
            "sample_type": sample_type,
            "host": host_val,
            "initial_host": initial_host,
            "optimal_host": optimal_host,
            "titer": titer_val,
            "storage_medium": storage_medium,
            "lifestyle": lifestyle,
            "phage_original_code": phage_original_code,
            "subtitle": subtitle,
        }

        tube_slots = parse_tube_slot_labels(position, meta)
        if expand_tubes and len(tube_slots) > 1:
            total_tubes = len(tube_slots)
            for idx, slot in enumerate(tube_slots, start=1):
                tube_loc = _format_single_tube_location(box_code, position, slot)
                records.append(
                    {
                        "name": display_name,
                        "latin_name": latin_name,
                        "vial_id": sample_code,
                        "code": sample_code,
                        "sn": sample_code,
                        "date": storage_date,
                        "location": tube_loc,
                        "passage": raw_passage,
                        "tube_order": f"{idx}/{total_tubes}",
                        "tube_index": idx,
                        "tube_total": total_tubes,
                        "tube_slot": slot,
                        "original_code": original_code,
                        "source_flag": source_flag,
                        "title": display_name,
                        "user": tube_loc,
                        "sample_code": sample_code,
                        "box_code": box_code,
                        **extra_fields,
                    }
                )
        else:
            single_loc = (
                _format_single_tube_location(box_code, position, tube_slots[0])
                if len(tube_slots) == 1 and box_code
                else (position or box_code or "未分配")
            )
            records.append(
                {
                    "name": display_name,
                    "latin_name": latin_name,
                    "vial_id": sample_code,
                    "code": sample_code,
                    "sn": sample_code,
                    "date": storage_date,
                    "location": single_loc,
                    "passage": raw_passage,
                    "tube_order": "1/1" if len(tube_slots) <= 1 else f"{len(tube_slots)}支",
                    "original_code": original_code,
                    "source_flag": source_flag,
                    "title": display_name,
                    "user": single_loc,
                    "sample_code": sample_code,
                    "box_code": box_code,
                    **extra_fields,
                }
            )
    return records


class ZebraLabelPrinterAdapter(LabelPrinterAdapter):
    """接入本项目的斑马打印适配器，将 `biobank.label_print.v1` 转为可执行标签记录队列。"""

    def __init__(self, default_template_id: str = "cryovial_2ml_dm") -> None:
        self.default_template_id = default_template_id

    def enqueue_print_job(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        jobs = payload.get("jobs") or []
        expanded_records = preservation_payload_to_label_records(payload, expand_tubes=True)
        return {
            "ok": True,
            "adapter": "zebra_integrated",
            "template_id": self.default_template_id,
            "print_status": str(payload.get("print_status") or "pending"),
            "job_count": len(jobs),
            "label_count": len(expanded_records),
            "records": expanded_records,
            "message": f"已为 {len(jobs)} 株样本生成 {len(expanded_records)} 张冻存管标签打印队列。",
        }
