# -*- coding: utf-8 -*-
"""
生工 16S 订单目录状态巡检与 12 列鉴定结果 CSV 导出服务
"""
import csv
import logging
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .sangon_order_manifest import (
    build_manifest_failed_csv_row,
    is_manifest_status_row,
    sort_sangon_query_key,
    summarize_order_sample_manifest,
)
from .schemas import SANGON_CSV_HEADERS, SANGON_ORIGINAL_CODE_HEADER
from ....core.blast_utils import parse_blast_csv, select_consensus_hit
from ....utils.translation.biology_translator import get_global_biology_translator

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent.parent


def _resolve_species_latin_col_idx(headers: List[str]) -> int:
    for idx, name in enumerate(headers):
        if str(name or "").strip() == "原始鉴定物种(拉丁文)":
            return idx
    if SANGON_ORIGINAL_CODE_HEADER in [str(h or "").strip() for h in headers]:
        return 4
    return 3


def normalize_sangon_csv_table(
    raw_rows: List[List[str]],
) -> Tuple[List[str], List[Dict[str, str]]]:
    """规范化生工 16S 结果表格，兼容历史 11 列并统一置“原始编号”于首列。"""
    if not raw_rows:
        return list(SANGON_CSV_HEADERS), []

    raw_headers = [str(h or "").strip() for h in raw_rows[0]]
    has_orig_col = SANGON_ORIGINAL_CODE_HEADER in raw_headers
    if has_orig_col:
        other_headers = [h for h in raw_headers if h != SANGON_ORIGINAL_CODE_HEADER]
        norm_headers = [SANGON_ORIGINAL_CODE_HEADER, *other_headers]
    else:
        norm_headers = [SANGON_ORIGINAL_CODE_HEADER, *raw_headers]

    rows: List[Dict[str, str]] = []
    for raw_r in raw_rows[1:]:
        if not raw_r or not any(str(cell or "").strip() for cell in raw_r):
            continue
        raw_map: Dict[str, str] = {
            raw_headers[idx]: str(raw_r[idx] if idx < len(raw_r) else "")
            for idx in range(len(raw_headers))
        }
        row_dict: Dict[str, str] = {
            h: (raw_map.get(h, "") if (h != SANGON_ORIGINAL_CODE_HEADER or has_orig_col) else "")
            for h in norm_headers
        }
        rows.append(row_dict)
    return norm_headers, rows


def load_existing_original_codes(csv_path: Path) -> Dict[str, str]:
    """从现有 16S 鉴定结果 CSV 中读取非空的 {查询序列: 原始编号} 映射，便于重跑保留。"""
    if not csv_path.exists() or not csv_path.is_file():
        return {}
    try:
        with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
            raw_rows = list(csv.reader(f))
    except OSError as exc:
        logger.warning("读取既有原编号映射失败 (%s): %s", csv_path, exc)
        return {}
    _, rows = normalize_sangon_csv_table(raw_rows)
    mapping: Dict[str, str] = {}
    for row in rows:
        qkey = str(row.get("查询序列") or "").strip()
        ocode = str(row.get(SANGON_ORIGINAL_CODE_HEADER) or "").strip()
        if qkey and ocode:
            mapping[qkey] = ocode
    return mapping


def _write_csv_atomic(csv_path: Path, headers: List[str], rows: List[Dict[str, str]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".sangon_csv_", suffix=".tmp", dir=str(csv_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for row in rows:
                writer.writerow([row.get(h, "") for h in headers])
        os.replace(tmp_path, csv_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def update_sangon_csv_original_codes(
    csv_path: Path,
    original_codes: Dict[str, str],
) -> Tuple[List[str], List[Dict[str, str]], int]:
    """将用户编辑的原始编号持久化回 16S鉴定结果.csv（UTF-8-BOM 原子替换）。"""
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        raw_rows = list(csv.reader(f))
    headers, rows = normalize_sangon_csv_table(raw_rows)
    clean_updates: Dict[str, str] = {
        str(k or "").strip(): str(v or "").strip()
        for k, v in (original_codes or {}).items()
        if str(k or "").strip()
    }
    updated_count = 0
    for row in rows:
        qkey = str(row.get("查询序列") or "").strip()
        if qkey and qkey in clean_updates:
            new_val = clean_updates[qkey]
            if row.get(SANGON_ORIGINAL_CODE_HEADER, "") != new_val:
                updated_count += 1
            row[SANGON_ORIGINAL_CODE_HEADER] = new_val

    _write_csv_atomic(csv_path, headers, rows)
    return headers, rows, updated_count


def merge_manifest_failed_rows_into_csv(csv_path: Path, order_dir: Path) -> int:
    """将已同步的真实失败/处理中样本按 -序号 补齐进既有 16S鉴定结果.csv（保留原编号）。"""
    if not csv_path.is_file():
        return 0
    manifest_summary = summarize_order_sample_manifest(
        order_dir, retrieved_identifiers=[], fallback_succeeded_count=0
    )
    if manifest_summary["sample_manifest_source"] != "order_page":
        return 0
    failed_samples = manifest_summary["failed_samples"]
    if not failed_samples:
        return 0

    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        raw_rows = list(csv.reader(f))
    headers, rows = normalize_sangon_csv_table(raw_rows)
    existing_keys = {str(r.get("查询序列") or "").strip() for r in rows if str(r.get("查询序列") or "").strip()}
    added = 0
    for fs in failed_samples:
        sno = str(fs.get("sample_no") or "").strip()
        if not sno or sno in existing_keys:
            continue
        rows.append(
            build_manifest_failed_csv_row(fs, headers, original_code=str(fs.get("original_code") or ""))
        )
        existing_keys.add(sno)
        added += 1
    if added == 0:
        return 0
    rows.sort(key=lambda r: sort_sangon_query_key(str(r.get("查询序列") or "")))
    _write_csv_atomic(csv_path, headers, rows)
    return added


def _resolve_query_col_idx(headers: List[str]) -> int:
    for idx, name in enumerate(headers):
        if str(name or "").strip() == "查询序列":
            return idx
    if SANGON_ORIGINAL_CODE_HEADER in [str(h or "").strip() for h in headers]:
        return 1
    return 0


def inspect_sangon_order_dir(order_dir: Path, project_root: Path = PROJECT_ROOT) -> Dict[str, Any]:
    """解析单个生工 16S 订单目录状态"""
    zip_dir = order_dir / "原始压缩包"
    raw_dir = order_dir / "原始数据"
    res_dir = order_dir / "BLAST结果"

    zips = sorted(zip_dir.glob("*.zip")) if zip_dir.exists() else []
    consensus_fastas: List[Path] = []
    ab1_names: List[str] = []
    ab1_count = 0
    total_raw_files = 0

    if raw_dir.exists():
        for p in raw_dir.rglob("*"):
            if p.is_file():
                total_raw_files += 1
                if p.name.endswith(".1.fasta") and "haplotype" not in p.name.lower():
                    consensus_fastas.append(p)
                elif p.suffix.lower() == ".ab1":
                    ab1_count += 1
                    ab1_names.append(p.name)

    csv_file = res_dir / "16S鉴定结果.csv"
    has_result_csv = csv_file.exists()
    total_rows = 0
    with_hits = 0
    no_hits = 0
    csv_mtime = ""
    csv_query_titles: List[str] = []

    if has_result_csv:
        csv_mtime = datetime.fromtimestamp(csv_file.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        try:
            with open(csv_file, "r", encoding="utf-8-sig", errors="replace") as f:
                reader = list(csv.reader(f))
                if len(reader) > 1:
                    latin_idx = _resolve_species_latin_col_idx(reader[0])
                    query_idx = _resolve_query_col_idx(reader[0])
                    for row in reader[1:]:
                        if not row:
                            continue
                        sp = row[latin_idx] if len(row) > latin_idx else ""
                        if is_manifest_status_row(sp):
                            continue
                        total_rows += 1
                        if len(row) > query_idx and str(row[query_idx] or "").strip():
                            csv_query_titles.append(str(row[query_idx]).strip())
                        if "No Hits" in sp or "未找到匹配项" in sp:
                            no_hits += 1
                        else:
                            with_hits += 1
        except Exception as exc:
            logger.warning("读取生工订单结果 CSV 失败 (%s): %s", csv_file, exc)

    retrieved_idents: List[str] = ab1_names or [p.name for p in consensus_fastas] or csv_query_titles
    manifest_summary = summarize_order_sample_manifest(
        order_dir,
        retrieved_identifiers=retrieved_idents,
        fallback_succeeded_count=ab1_count or len(consensus_fastas) or total_rows,
    )

    task_id = f"{order_dir.name}_16s"
    blast_reports_dir = project_root / "results" / "blast" / task_id / "reports"
    blast_csv_count = len(list(blast_reports_dir.glob("*.csv"))) if blast_reports_dir.exists() else 0

    parts = order_dir.name.split("_", 1)
    order_date = parts[0] if len(parts) > 1 else ""
    order_no = parts[1] if len(parts) > 1 else order_dir.name

    status = "pending"
    if has_result_csv and total_rows > 0:
        status = "completed"
    elif blast_csv_count > 0:
        status = "blasted"
    elif len(consensus_fastas) > 0:
        status = "extracted"
    elif len(zips) > 0:
        status = "downloaded"

    return {
        "dir_name": order_dir.name,
        "order_date": order_date,
        "order_no": order_no,
        "order_path": str(order_dir),
        "status": status,
        "zip_count": len(zips),
        "zip_files": [{"name": z.name, "size_kb": round(z.stat().st_size / 1024, 1)} for z in zips],
        "raw_file_count": total_raw_files,
        "consensus_fasta_count": len(consensus_fastas),
        "ab1_count": ab1_count,
        "blast_task_id": task_id,
        "blast_report_count": blast_csv_count,
        "has_result_csv": has_result_csv,
        "result_csv_path": str(csv_file) if has_result_csv else "",
        "result_mtime": csv_mtime,
        "total_samples": total_rows,
        "with_hits": with_hits,
        "no_hits": no_hits,
        **manifest_summary,
    }


def sangon_csv_sort_key(p: Path):
    m_num = re.search(r"_-(\d+)(?:_\d+)?\.csv$", p.name)
    if m_num:
        return (0, int(m_num.group(1)), p.name)
    return (1, 0, p.name)


def export_sangon_order_csv(
    task_id: str,
    out_dir: Path,
    project_root: Path = PROJECT_ROOT,
    translator_factory=get_global_biology_translator,
) -> Dict[str, int]:
    """解析 BLAST 报告并调用 BiologyTranslator 翻译导出 12 列 16S鉴定结果.csv（保留既有原编号）"""
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "16S鉴定结果.csv"
    existing_original_codes = load_existing_original_codes(out_path)
    reports_dir = project_root / "results" / "blast" / task_id / "reports"
    csv_files = sorted(reports_dir.glob("*.csv"), key=sangon_csv_sort_key) if reports_dir.exists() else []

    all_species = set()
    results = []

    for csv_path in csv_files:
        m = re.search(r"_-(\d+)(?:_\d+)?\.csv$", csv_path.name)
        query_title = f"-{m.group(1)}" if m else csv_path.stem

        hits = parse_blast_csv(str(csv_path), limit=50)
        best = select_consensus_hit(hits) if hits else None
        if not best:
            results.append({
                "queryTitle": query_title,
                "speciesName": "未找到匹配项 (No Hits)",
                "genusStrain": "",
                "geneSource": "",
                "seqType": "",
                "identity": 0.0,
                "evalue": "-",
                "accession": "-",
                "hitTitle": "",
            })
            continue

        species = best.get("species", "Unknown")
        all_species.add(species)
        if best.get("consensusList"):
            for c in best["consensusList"]:
                if c.get("name"):
                    all_species.add(c["name"])

        results.append({
            "queryTitle": query_title,
            "speciesName": species,
            "genusStrain": f"{best.get('genus', '')} · {best.get('strain', '')}".strip(" ·"),
            "geneSource": best.get("gene_type", best.get("gene_source", "")),
            "seqType": best.get("seq_type", ""),
            "identity": float(str(best.get("similarity", "0")).replace("%", "")) if best.get("similarity") else 0.0,
            "evalue": str(best.get("evalue", "N/A")),
            "accession": best.get("acc", "N/A"),
            "hitTitle": best.get("title", ""),
        })

    translator = translator_factory()
    translated_map = translator.translate_batch(list(all_species), category="species") if all_species else {}

    def _format_row(hit: Dict[str, Any]) -> List[str]:
        full_trans = hit.get("translatedName") or ""
        main_trans = full_trans
        prob_trans = "-"

        full_orig = hit.get("speciesName") or ""
        main_orig = full_orig
        prob_orig = "-"

        if "(" in full_trans and "%" in full_trans:
            m_tr = re.match(r"^([^,(]+)\s*\(", full_trans)
            if m_tr:
                main_trans = m_tr.group(1).strip()
                prob_trans = full_trans

        if "(" in full_orig and "%" in full_orig:
            m_or = re.match(r"^([^,(]+)\s*\(", full_orig)
            if m_or:
                main_orig = m_or.group(1).strip()
                prob_orig = full_orig

        gene_seq = hit.get("geneSource", "")
        if hit.get("seqType"):
            gene_seq = f"{hit.get('geneSource', '')} ({hit.get('seqType', '')})"

        return [
            existing_original_codes.get(hit["queryTitle"], ""),
            hit["queryTitle"],
            main_trans,
            prob_trans,
            main_orig,
            prob_orig,
            hit.get("genusStrain", ""),
            gene_seq,
            f"{hit.get('identity', 0.0):.1f}%",
            hit.get("evalue", "-"),
            hit.get("accession", "-"),
            hit.get("hitTitle", ""),
        ]

    for r in results:
        r["translatedName"] = translated_map.get(r["speciesName"])

    row_dicts: List[Dict[str, str]] = []
    seen_qkeys: set[str] = set()
    for r in results:
        formatted = _format_row(r)
        row_dict = {SANGON_CSV_HEADERS[idx]: formatted[idx] for idx in range(len(SANGON_CSV_HEADERS))}
        row_dicts.append(row_dict)
        seen_qkeys.add(str(r["queryTitle"]).strip())

    # 若订单已同步真实生工明细，将失败/处理中样本按 -序号 混排写入自动化导出的 CSV
    manifest_summary = summarize_order_sample_manifest(
        out_dir.parent,
        retrieved_identifiers=[str(r["queryTitle"]) for r in results],
        fallback_succeeded_count=len(results),
    )
    if manifest_summary["sample_manifest_source"] == "order_page":
        for fs in manifest_summary["failed_samples"]:
            sno = str(fs.get("sample_no") or "").strip()
            if not sno or sno in seen_qkeys:
                continue
            ocode = existing_original_codes.get(sno) or str(fs.get("original_code") or "")
            row_dicts.append(build_manifest_failed_csv_row(fs, SANGON_CSV_HEADERS, original_code=ocode))
            seen_qkeys.add(sno)

    row_dicts.sort(key=lambda r: sort_sangon_query_key(str(r.get("查询序列") or "")))
    _write_csv_atomic(out_path, list(SANGON_CSV_HEADERS), row_dicts)

    with_hits = sum(1 for r in results if "No Hits" not in r["speciesName"])
    no_hits = sum(1 for r in results if "No Hits" in r["speciesName"])
    return {"total": len(results), "with_hits": with_hits, "no_hits": no_hits}

