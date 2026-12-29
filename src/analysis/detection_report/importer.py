# -*- coding: utf-8 -*-
"""检测结果多格式表格导入（CSV/TSV/XLSX/XLS）与历史标注 Excel 回灌。"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import math
import re
import unicodedata
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, Iterable, List, Optional, Tuple

from .constants import (
    COLUMN_ALIASES,
    MAX_IMPORT_FILE_BYTES,
    MAX_SHEET_COLS,
    MAX_SHEET_ROWS,
    MAX_XLSX_UNCOMPRESSED_BYTES,
    SCHEMA_VERSION,
    group_id_from_sample,
    infer_control_category,
    is_control_name,
    is_no_hit,
    is_sequencing_failed,
    normalize_tag,
    now_iso,
    prefill_no_hit_row,
)
from .flags_and_summary import compute_flags
from .paths import DEFAULT_METHOD_TEXT, load_report_config, resolve_actual_16s_database_text


class SheetSelectionError(ValueError):
    """Excel 含多个有效检测结果工作表时抛出，交由前端引导用户单选。"""

    def __init__(self, sheets: List[Dict[str, Any]]) -> None:
        self.sheets = sheets
        super().__init__("请选择要导入的检测结果工作表")


def header_key(value: str) -> str:
    return re.sub(r"[\s_\u200b-\u200f\ufeff]+", "", unicodedata.normalize("NFKC", value).casefold())


def column_mapping(names: List[str]) -> Dict[str, Optional[str]]:
    normalized: Dict[str, str] = {}
    for name in names:
        key = header_key(name)
        if not key:
            continue
        if key in normalized:
            raise ValueError(f"表头存在重复列：{name}；请为每列使用不同名称")
        normalized[key] = name
    return {
        field: next((normalized[header_key(alias)] for alias in aliases if header_key(alias) in normalized), None)
        for field, aliases in COLUMN_ALIASES.items()
    }


def identity_scale(values: Iterable[Any]) -> str:
    """整列识别 0-1 比例或 0-100 百分数；混用时直接报错拒绝导入。"""
    bare: List[float] = []
    explicit = False
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        if text.endswith("%"):
            explicit = True
            continue
        try:
            num = float(text)
        except ValueError:
            continue
        if math.isfinite(num) and 0 <= num <= 100:
            bare.append(num)
    if any(0 < x < 1 for x in bare) and (explicit or any(x > 1 for x in bare)):
        raise ValueError("相似度列可能混用了 0-1 比例和百分数，请统一为带 % 号的百分数后导入（如 99.9%）")
    return "fraction" if bare and not explicit and all(x <= 1 for x in bare) else "percent"


def identity_value(value: Any, scale: str = "percent", allow_missing: bool = False) -> Optional[float]:
    text = "" if value is None else str(value).strip()
    if allow_missing and not text:
        return None
    if allow_missing and text in ("-", "—"):
        return None
    try:
        num = float(text.rstrip("%"))
    except ValueError as exc:
        raise ValueError("相似度不是有效数字：" + (text or "空值")) from exc
    if not math.isfinite(num) or not 0 <= num <= 100:
        raise ValueError("相似度必须在 0 至 100% 之间：" + text)
    if scale == "fraction" and not text.endswith("%"):
        if num > 1:
            raise ValueError("比例相似度必须在 0 至 1 之间：" + text)
        num = round(num * 100, 12)
    return num


def identity_text(value: Optional[float]) -> str:
    return "—" if value is None else f"{value:.2f}%"


def cell_text(value: Any, fmt: str = "") -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (float, int)):
        numeric_format = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", fmt).split(";")[0]
        if "%" in numeric_format:
            return format(value * 100, ".12g") + "%"
        if re.fullmatch(r"0+", numeric_format) and value >= 0 and float(value).is_integer():
            return str(int(value)).zfill(len(numeric_format))
        return format(value, ".15g")
    return str(value)


class _XLSXBook:
    def __init__(self, formulas: Any, values: Any) -> None:
        self._formulas = formulas
        self._values = values

    def sheets(self) -> List[str]:
        return [s.title for s in self._formulas if s.sheet_state == "visible"]

    def rows(self, name: str, start: int = 1, stop: Optional[int] = None) -> Generator[Tuple[int, List[Tuple[str, str]]], None, None]:
        fs = self._formulas[name]
        vs = self._values[name]
        fs.reset_dimensions()
        vs.reset_dimensions()
        for row_idx, (frow, vrow) in enumerate(
            zip(fs.iter_rows(min_row=start, max_row=stop), vs.iter_rows(min_row=start, max_row=stop)),
            start,
        ):
            if row_idx > MAX_SHEET_ROWS:
                raise ValueError(f"工作表超过 {MAX_SHEET_ROWS} 行，请拆分后导入")
            if len(frow) > MAX_SHEET_COLS:
                raise ValueError(f"工作表超过 {MAX_SHEET_COLS} 列，请移除无关列后导入")
            cells: List[Tuple[str, str]] = []
            for fcell, vcell in zip(frow, vrow):
                err = ""
                if fcell.data_type == "f" and vcell.value is None:
                    err = "公式没有已保存的计算结果，请在 Excel 中重新计算并保存，或粘贴为值后导入"
                if vcell.data_type == "e":
                    err = "单元格包含错误值 " + str(vcell.value)
                cells.append((cell_text(vcell.value, fcell.number_format or ""), err))
            yield row_idx, cells


class _XLSBook:
    def __init__(self, book: Any, xlrd_mod: Any) -> None:
        self._book = book
        self._xlrd = xlrd_mod

    def sheets(self) -> List[str]:
        return [
            self._book.sheet_by_index(i).name
            for i in range(self._book.nsheets)
            if self._book.sheet_by_index(i).visibility == 0
        ]

    def rows(self, name: str, start: int = 1, stop: Optional[int] = None) -> Generator[Tuple[int, List[Tuple[str, str]]], None, None]:
        sheet = self._book.sheet_by_name(name)
        xr = self._xlrd
        if sheet.ncols > MAX_SHEET_COLS:
            raise ValueError(f"工作表超过 {MAX_SHEET_COLS} 列，请移除无关列后导入")
        end = min(sheet.nrows, stop or sheet.nrows)
        if end > MAX_SHEET_ROWS:
            raise ValueError(f"工作表超过 {MAX_SHEET_ROWS} 行，请拆分后导入")
        for r_idx in range(start - 1, end):
            cells: List[Tuple[str, str]] = []
            for c_idx in range(sheet.ncols):
                c = sheet.cell(r_idx, c_idx)
                val = c.value
                err = ""
                if c.ctype == xr.XL_CELL_ERROR:
                    err = "单元格包含错误值 " + xr.error_text_from_code.get(val, str(val))
                elif c.ctype == xr.XL_CELL_DATE:
                    val = xr.xldate_as_datetime(val, self._book.datemode)
                elif c.ctype == xr.XL_CELL_BOOLEAN:
                    val = bool(val)
                xf = self._book.xf_list[sheet.cell_xf_index(r_idx, c_idx)]
                fmt = self._book.format_map[xf.format_key].format_str
                cells.append((cell_text(val, fmt), err))
            yield r_idx + 1, cells


@contextmanager
def _open_workbook(blob: bytes, filename: str) -> Generator[_XLSXBook | _XLSBook, None, None]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".xlsx":
        from openpyxl import load_workbook

        formula_book = None
        value_book = None
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as archive:
                total_size = sum(info.file_size for info in archive.infolist())
                if total_size > MAX_XLSX_UNCOMPRESSED_BYTES:
                    raise ValueError("Excel 解压后过大，请精简工作表后导入")
            formula_book = load_workbook(io.BytesIO(blob), read_only=True, data_only=False, keep_links=False)
            value_book = load_workbook(io.BytesIO(blob), read_only=True, data_only=True, keep_links=False)
        except ValueError:
            if formula_book:
                formula_book.close()
            if value_book:
                value_book.close()
            raise
        except Exception as exc:
            if formula_book:
                formula_book.close()
            if value_book:
                value_book.close()
            raise ValueError("无法读取 XLSX 文件，请确认未加密、未损坏并使用标准 Excel 格式保存") from exc
        try:
            yield _XLSXBook(formula_book, value_book)
        finally:
            formula_book.close()
            value_book.close()
    else:
        try:
            import xlrd
        except ImportError as exc:
            raise ValueError("当前环境未安装 xlrd 组件，请安装 requirements.txt 或将 .xls 另存为 .xlsx 后导入") from exc
        try:
            book = xlrd.open_workbook(
                file_contents=blob,
                formatting_info=True,
                on_demand=True,
                logfile=io.StringIO(),
            )
        except Exception as exc:
            raise ValueError("无法读取 XLS 文件，请确认是未加密的 Excel 97-2003 工作簿") from exc
        try:
            yield _XLSBook(book, xlrd)
        finally:
            book.release_resources()


def _read_excel_records(
    blob: bytes,
    filename: str,
    sheet: Optional[str] = None,
) -> Tuple[List[str], List[Dict[str, str]], Dict[str, Any]]:
    with _open_workbook(blob, filename) as book:
        candidates: List[Dict[str, Any]] = []
        for sname in book.sheets():
            for row_idx, cells in book.rows(sname, stop=30):
                names = [c[0].strip() for c in cells]
                keys = {header_key(n) for n in names}
                has_required = all(
                    any(header_key(a) in keys for a in COLUMN_ALIASES[k]) for k in ("latin", "identity")
                )
                if not has_required:
                    continue
                column_mapping(names)
                candidates.append({"name": sname, "header_row": row_idx})
                break

        if sheet is not None and not any(s["name"] == sheet for s in candidates):
            raise ValueError("所选工作表不存在或缺少鉴定物种、相似度列，请重新选择")
        if not candidates:
            raise ValueError("前 30 行中未找到检测结果表头；需要“原始鉴定物种(拉丁文)”和“相似度”等列名")
        if sheet is None and len(candidates) > 1:
            raise SheetSelectionError(candidates)

        selected = next(s for s in candidates if s["name"] == sheet) if sheet is not None else candidates[0]
        sname = str(selected["name"])
        header_row = int(selected["header_row"])
        headers: List[str] = []
        records: List[Dict[str, str]] = []
        for row_idx, cells in book.rows(sname, start=header_row):
            if row_idx == header_row:
                headers = [c[0].strip() or f"未命名列{i + 1}" for i, c in enumerate(cells)]
                column_mapping(headers)
                continue
            if not any(v or err for v, err in cells):
                continue
            if len(cells) > len(headers) and any(v or err for v, err in cells[len(headers):]):
                raise ValueError(f"{sname} 第 {row_idx} 行超出表头列范围，请补齐列名")
            for col_idx, (_, err) in enumerate(cells):
                if err:
                    raise ValueError(f"{sname} 第 {row_idx} 行第 {col_idx + 1} 列：{err}")
            records.append({h: cells[i][0] if i < len(cells) else "" for i, h in enumerate(headers)})
        if not records:
            raise ValueError("所选工作表没有检测数据行")
        return headers, records, {"format": Path(filename).suffix.lower().lstrip("."), "sheet": sname, "header_row": header_row}


def _read_delimited_records(blob: bytes, filename: str) -> Tuple[List[str], List[Dict[str, str]], Dict[str, Any]]:
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("CSV/TSV 文件必须为 UTF-8 编码，请另存为 UTF-8 CSV 后重新导入") from exc

    sample = text[:8192]
    suffix = Path(filename).suffix.lower()
    if suffix == ".tsv":
        delimiter = "\t"
    else:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = ","

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    raw_rows = [row for row in reader if any(str(c).strip() for c in row)]
    if len(raw_rows) < 2:
        raise ValueError("表格至少需要包含表头和一行数据")
    headers = [str(c).strip() or f"未命名列{i + 1}" for i, c in enumerate(raw_rows[0])]
    column_mapping(headers)
    records = [
        {h: str(row[i]).strip() if i < len(row) else "" for i, h in enumerate(headers)}
        for row in raw_rows[1:]
    ]
    return headers, records, {"format": suffix.lstrip(".") or "csv", "sheet": "", "header_row": 1}


def _normalize_records(
    headers: List[str],
    records: List[Dict[str, str]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]], bool]:
    mapping = column_mapping(headers)
    if not mapping["latin"] or not mapping["identity"]:
        raise ValueError("缺少必需列：原始鉴定物种(拉丁文) 或 相似度 (Identity)")

    id_col = mapping["id"]
    query_col = mapping["query"]
    latin_col = mapping["latin"]
    species_col = mapping["species"]
    dist_col = mapping["distribution"]
    ident_col = mapping["identity"]
    evalue_col = mapping["evalue"]
    acc_col = mapping["accession"]
    title_col = mapping["title"]

    scale = identity_scale(rec.get(ident_col, "") for rec in records)
    generated_ids = not id_col and not query_col

    raw_sids = [
        str(rec.get(id_col, "")).strip() if id_col else ""
        for rec in records
    ]
    sid_counts: Dict[str, int] = {}
    for sid in raw_sids:
        if sid:
            sid_counts[sid] = sid_counts.get(sid, 0) + 1

    rows: List[Dict[str, Any]] = []
    groups: Dict[str, Dict[str, Any]] = {}
    seen_ids: set[str] = set()

    for idx, rec in enumerate(records, 1):
        source_sid = raw_sids[idx - 1]
        query_val = str(rec.get(query_col, "")).strip() if query_col else ""
        if source_sid and sid_counts.get(source_sid, 0) == 1:
            rec_id = source_sid
            gid = group_id_from_sample(source_sid)
        elif source_sid and query_val:
            rec_id = query_val
            gid = group_id_from_sample(source_sid)
        elif query_val:
            rec_id = query_val
            gid = group_id_from_sample(query_val)
        elif generated_ids:
            rec_id = f"R{idx:06d}"
            gid = rec_id
        else:
            rec_id = source_sid or f"R{idx:06d}"
            gid = group_id_from_sample(rec_id)

        if rec_id in seen_ids:
            raise ValueError(f"第 {idx} 行存在重复样本编号或查询序列：{rec_id}，无法唯一识别记录")
        seen_ids.add(rec_id)

        latin_val = str(rec.get(latin_col, "")).strip()
        species_val = str(rec.get(species_col, "")).strip() if species_col else ""
        no_hit = is_no_hit({"latin": latin_val})
        ident_val = identity_value(rec.get(ident_col, ""), scale=scale, allow_missing=no_hit)

        row_obj: Dict[str, Any] = {
            "id": rec_id,
            "original_code": source_sid,
            "source_sample_id": source_sid or rec_id,
            "group": gid,
            "source_group": gid,
            "species": species_val,
            "latin": latin_val,
            "distribution": str(rec.get(dist_col, "")).strip() if dist_col else "",
            "identity": ident_val,
            "evalue": str(rec.get(evalue_col, "")).strip() if evalue_col else "",
            "accession": str(rec.get(acc_col, "")).strip() if acc_col else "",
            "title": str(rec.get(title_col, "")).strip() if title_col else "",
            "query": query_val,
            "raw": dict(rec),
            "tag": "未匹配" if no_hit else "待判断",
            "tag_source": "auto",
            "note": "",
            "reviewed": False,
            "included": True,
            "exclude_reason": "",
            "flags": [],
        }
        is_ctrl = is_control_name(gid) or is_control_name(source_sid) or is_control_name(query_val)
        row_obj["flags"] = compute_flags(row_obj)
        if no_hit:
            prefill_no_hit_row(row_obj, is_ctrl)
        if not is_ctrl and is_sequencing_failed(row_obj):
            row_obj["included"] = False
            row_obj["exclude_reason"] = "未获得有效可读序列"
        rows.append(row_obj)

        if gid not in groups:
            ctrl_cat = infer_control_category(f"{gid} {source_sid} {query_val}") if is_ctrl else "待分类"
            groups[gid] = {
                "id": gid,
                "name": "",
                "category": ctrl_cat,
                "pond": "",
                "phase": "不适用" if is_ctrl else "待确认",
                "phase_source": "auto" if is_ctrl else "",
                "label": "",
                "scope": "control" if is_ctrl else "include",
                "confirmed": False,
                "reason": "",
            }
        elif is_ctrl and groups[gid].get("scope") != "control":
            groups[gid]["scope"] = "control"
            groups[gid]["category"] = infer_control_category(f"{gid} {source_sid} {query_val}")
            groups[gid]["phase"] = "不适用"
            groups[gid]["phase_source"] = "auto"

    # 若非质控组内全部记录均为测序失败，默认排除，避免对外报告出现未做出的样本
    for gid, grp in groups.items():
        if grp.get("scope") != "include":
            continue
        grp_rows = [r for r in rows if r["group"] == gid]
        if grp_rows and all(is_sequencing_failed(r) for r in grp_rows):
            grp["scope"] = "exclude"
            grp["category"] = "未获有效序列"
            grp["phase"] = "不适用"
            grp["phase_source"] = "auto"
            grp["reason"] = "未获得有效可读序列"

    return rows, groups, generated_ids


def build_project_from_table(
    blob: bytes,
    filename: str,
    sheet: Optional[str] = None,
) -> Dict[str, Any]:
    """解析上传的 CSV/TSV/XLSX/XLS 文件并生成初始化检测报告项目结构。"""
    if not blob:
        raise ValueError("导入文件为空")
    if len(blob) > MAX_IMPORT_FILE_BYTES:
        raise ValueError("单个导入文件不能超过 18MB")

    suffix = Path(filename).suffix.lower()
    if suffix in (".xlsx", ".xls"):
        headers, records, info = _read_excel_records(blob, filename, sheet=sheet)
    elif suffix in (".csv", ".tsv"):
        headers, records, info = _read_delimited_records(blob, filename)
    else:
        raise ValueError("仅支持 .csv、.tsv、.xlsx 或 .xls 格式表格")

    rows, groups, generated_ids = _normalize_records(headers, records)
    cfg = load_report_config()
    today = now_iso()[:10]
    project_id = uuid.uuid4().hex
    stem = Path(filename).stem
    return {
        "schema": SCHEMA_VERSION,
        "project_id": project_id,
        "created": now_iso(),
        "modified": now_iso(),
        "source_name": Path(filename).name,
        "source_sha256": hashlib.sha256(blob).hexdigest(),
        "csv_import": {**info, "generated_ids": generated_ids},
        "meta": {
            "title": f"{stem} 16S rRNA 基因测序检测报告",
            "report_number": "",
            "report_date": today,
            "collection_date": "",
            "received_date": "",
            "species": "",
            "animal_category": "",
            "pond": "",
            "client": "",
            "logistics": "",
            "received": "",
            "method": str(cfg.get("default_method") or DEFAULT_METHOD_TEXT),
            "database": str(cfg.get("default_database") or resolve_actual_16s_database_text()),
            "reviewer": "",
        },
        "rows": rows,
        "groups": groups,
        "taxon_names": {},
        "genus_names": {},
        "photos": [],
        "report_edits": {},
        "summary_manual": {},
        "qc_review": "",
        "qc_ack": False,
        "knowledge": {
            "interpretation": "",
            "limitations": "",
            "recommendations": "",
            "references": [],
            "reference_mode": "cited",
            "approved": False,
            "basis": "",
        },
        "audit": [{"time": now_iso(), "action": "导入原始检测表", "detail": f"{Path(filename).name}（{len(rows)} 条）"}],
    }


def _annotation_key(
    group: str,
    species: Any,
    distribution: Any,
    ident: Optional[float],
    accession: Any,
) -> Tuple[str, str, str, Optional[float], str]:
    rounded = round(ident, 4) if isinstance(ident, (int, float)) else None
    return (
        str(group or "").strip(),
        str(species or "").strip(),
        str(distribution or "").strip(),
        rounded,
        str(accession or "").strip(),
    )


def apply_annotations(project: Dict[str, Any], blob: bytes) -> Dict[str, Any]:
    """将历史标注 Excel（.xlsx）按五元组唯一匹配回灌至项目，不修改原始字段。"""
    import copy
    from openpyxl import load_workbook

    result = copy.deepcopy(project)
    wb = load_workbook(io.BytesIO(blob), data_only=True)
    matches = 0
    unmatched: List[str] = []
    used: set[str] = set()

    lookup: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for row in result["rows"]:
        key = _annotation_key(
            row.get("source_group", row["group"]),
            row.get("species"),
            row.get("distribution"),
            row.get("identity"),
            row.get("accession"),
        )
        lookup.setdefault(key, []).append(row)

    try:
        for ws in wb:
            header_row: Optional[int] = None
            cols: Dict[str, int] = {}
            for line in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 20)):
                vals = {str(c.value).strip(): c.column for c in line if c.value is not None and c.column is not None}
                if "样本编号" in vals:
                    header_row = line[0].row
                    cols = vals
                    break
            if header_row is None:
                continue

            ident_col = cols.get("相似度 (Identity)") or cols.get("相似度")
            scale = identity_scale(
                cell_text(ws.cell(n, ident_col).value, ws.cell(n, ident_col).number_format or "")
                for n in range(header_row + 1, ws.max_row + 1)
                if ident_col and str(ws.cell(n, cols["样本编号"]).value or "").strip()
            )
            for n in range(header_row + 1, ws.max_row + 1):
                sid = str(ws.cell(n, cols["样本编号"]).value or "").strip()
                if not sid:
                    continue
                ident_raw = cell_text(ws.cell(n, ident_col).value, ws.cell(n, ident_col).number_format or "") if ident_col else ""
                latin_col = cols.get("原始鉴定物种(拉丁文)") or cols.get("拉丁文")
                latin_val = ws.cell(n, latin_col).value if latin_col else ""
                try:
                    ident = identity_value(ident_raw, scale=scale, allow_missing=is_no_hit({"latin": latin_val}))
                except ValueError:
                    unmatched.append(f"{ws.title}!{n} 相似度无法识别")
                    continue

                sp_col = cols.get("鉴定物种(中文翻译)") or cols.get("鉴定物种")
                dist_col = cols.get("鉴定概率分布(中文翻译)") or cols.get("鉴定概率分布")
                acc_col = cols.get("访问号")
                key = _annotation_key(
                    group_id_from_sample(sid),
                    ws.cell(n, sp_col).value if sp_col else "",
                    ws.cell(n, dist_col).value if dist_col else "",
                    ident,
                    ws.cell(n, acc_col).value if acc_col else "",
                )
                candidates = [r for r in lookup.get(key, []) if r["id"] not in used]
                exact = [r for r in candidates if r["id"] == sid or r.get("source_sample_id") == sid]
                if exact:
                    candidates = exact
                if len(candidates) != 1:
                    unmatched.append(f"{ws.title}!{n} {sid} 无唯一匹配")
                    continue

                row = candidates[0]
                used.add(row["id"])
                matches += 1
                label = str(ws.cell(n, max(1, cols["样本编号"] - 1)).value or "").strip()
                row["annotation_label"] = label
                grp = result["groups"][row["group"]]
                if label and not grp.get("label"):
                    grp["label"] = label
                    if label in ("鱼", "体表水", "鱼体表水", "水", "塘水", "鱼塘水"):
                        grp["category"] = {"体表水": "鱼体表水", "水": "鱼塘水", "塘水": "鱼塘水"}.get(label, label)
                    elif re.fullmatch(r"\+?[A-Za-z]\d+", label):
                        grp["category"] = "鱼塘水"
                        grp["pond"] = label.lstrip("+")
                        grp["phase"] = "处理后" if label.startswith("+") else "处理前"
                        grp["phase_source"] = "标注表"
                    grp["confirmed"] = False

                comments = [str(c.comment.text) for c in ws[n] if c.comment]
                if comments:
                    row["note"] = "\n".join(comments)
                tag_col = cols.get("标注") or cols.get("风险标签")
                tag_val = str(ws.cell(n, tag_col).value or "").strip() if tag_col else ""
                if tag_val:
                    normalized = normalize_tag(tag_val)
                    if normalized != "待判断" or tag_val in ("待判断", "资料不足待核实", "近缘种待复核"):
                        row["tag"] = normalized
                        row["tag_source"] = "标注表"
    finally:
        wb.close()

    result["annotation_import"] = {"matched": matches, "unmatched": unmatched, "time": now_iso()}
    result.setdefault("audit", []).append(
        {"time": now_iso(), "action": "导入标注表", "detail": f"匹配 {matches} 条，未匹配 {len(unmatched)} 条"}
    )
    return result
