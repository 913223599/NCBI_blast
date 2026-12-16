# -*- coding: utf-8 -*-
"""
本地文件同步连接器 (LocalFileSyncConnector, plugin_id="local_file_sync")。

支持读取本地单个 `.xlsx` / `.csv` / `.tsv` / `.json` 文件或目录自动发现上述表格文件。
`openpyxl` 在函数内部按需延迟导入，确保无可选依赖的 CI 环境可安全导入。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .base import (
    BaseDocConnector,
    ConfigFieldSchema,
    ConnectionTestResult,
    ConnectorManifest,
    SheetMeta,
    TabularDataset,
)

_SUPPORTED_EXTS = (".xlsx", ".csv", ".tsv", ".json")
_ALLOWED_ENCODINGS = ("utf-8-sig", "utf-8")


def _resolve_encoding(config: Dict[str, Any]) -> str:
    raw = str(config.get("encoding") or "utf-8-sig").strip().lower()
    if raw in _ALLOWED_ENCODINGS:
        return raw
    return "utf-8-sig"


def _resolve_target_path(config: Dict[str, Any]) -> Path:
    raw_path = str(config.get("path") or "").strip()
    if not raw_path:
        raise ValueError("本地文件连接器缺少配置字段: path")
    return Path(raw_path).expanduser().resolve()


def _discover_files(base_dir: Path) -> List[Path]:
    files = [
        p
        for p in sorted(base_dir.iterdir(), key=lambda item: item.name.lower())
        if p.is_file() and p.suffix.lower() in _SUPPORTED_EXTS
    ]
    return files


def _load_openpyxl() -> Any:
    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError as exc:
        raise RuntimeError("需要安装 openpyxl 才能解析 .xlsx 文件") from exc
    return openpyxl


def _read_delimited_file(file_path: Path, encoding: str, delimiter: str) -> Tuple[List[str], List[List[Any]]]:
    with open(file_path, "r", encoding=encoding, newline="") as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        rows_raw = [list(row) for row in reader if any(str(cell).strip() for cell in row)]
    if not rows_raw:
        return [], []
    headers = [str(cell).strip() for cell in rows_raw[0]]
    width = len(headers)
    normalized_rows: List[List[Any]] = []
    for row in rows_raw[1:]:
        padded = row[:width] + [""] * max(0, width - len(row))
        normalized_rows.append(padded)
    return headers, normalized_rows


def _read_json_file(file_path: Path, encoding: str) -> Tuple[List[str], List[List[Any]], Any]:
    with open(file_path, "r", encoding=encoding) as fh:
        payload = json.load(fh)

    if isinstance(payload, dict) and isinstance(payload.get("headers"), list) and isinstance(payload.get("rows"), list):
        headers = [str(h) for h in payload["headers"]]
        rows = [list(r) if isinstance(r, list) else [r] for r in payload["rows"]]
        return headers, rows, payload

    if isinstance(payload, list):
        dict_items = [item for item in payload if isinstance(item, dict)]
        if not dict_items:
            return [], [], payload
        headers: List[str] = []
        seen: set[str] = set()
        for item in dict_items:
            for key in item.keys():
                key_str = str(key)
                if key_str not in seen:
                    seen.add(key_str)
                    headers.append(key_str)
        rows = [[item.get(h, "") for h in headers] for item in dict_items]
        return headers, rows, payload

    raise ValueError("JSON 文件结构必须为对象数组或 {headers, rows} 格式")


class LocalFileSyncConnector(BaseDocConnector):
    """本地表格文件与文件夹同步连接器。"""

    @property
    def manifest(self) -> ConnectorManifest:
        return ConnectorManifest(
            plugin_id="local_file_sync",
            name="本地文件同步",
            version="1.0.0",
            description="读取本地 .xlsx / .csv / .tsv / .json 文件或自动发现目录中的试验表格",
            category="local",
            auth_type="local",
            capabilities=["test_connection", "list_sheets", "fetch_sheet"],
            optional_dependencies=["openpyxl"],
            source_kind="builtin",
            config_schema=[
                ConfigFieldSchema(
                    key="path",
                    label="文件或目录路径",
                    field_type="path",
                    required=True,
                    placeholder="data/host_range.xlsx",
                    help_text="支持单个表格文件，或包含多个表格文件的本地目录",
                ),
                ConfigFieldSchema(
                    key="sheet_name",
                    label="默认工作表或文件名",
                    field_type="text",
                    required=False,
                    placeholder="Sheet1 或 assays.csv",
                ),
                ConfigFieldSchema(
                    key="encoding",
                    label="文本编码",
                    field_type="select",
                    required=False,
                    default="utf-8-sig",
                    options=[
                        {"label": "UTF-8 (含 BOM 兼容)", "value": "utf-8-sig"},
                        {"label": "UTF-8 (标准)", "value": "utf-8"},
                    ],
                ),
            ],
        )

    def test_connection(self, config: Dict[str, Any], secrets: Dict[str, str]) -> ConnectionTestResult:
        del secrets
        try:
            target = _resolve_target_path(config)
        except ValueError as exc:
            return ConnectionTestResult(ok=False, message=str(exc))

        if not target.exists():
            return ConnectionTestResult(ok=False, message=f"路径不存在: {target}")

        if target.is_dir():
            files = _discover_files(target)
            if not files:
                return ConnectionTestResult(ok=False, message=f"目录中未发现支持的表格文件: {target}")
            return ConnectionTestResult(
                ok=True,
                message=f"目录就绪，共发现 {len(files)} 个表格文件",
                details={"file_count": len(files), "files": [f.name for f in files[:20]]},
            )

        ext = target.suffix.lower()
        if ext not in _SUPPORTED_EXTS:
            return ConnectionTestResult(ok=False, message=f"不支持的文件类型: {ext}")
        if ext == ".xlsx":
            try:
                _load_openpyxl()
            except RuntimeError as exc:
                return ConnectionTestResult(ok=False, message=str(exc))
        return ConnectionTestResult(
            ok=True,
            message=f"本地文件就绪: {target.name}",
            details={"path": str(target), "size_bytes": target.stat().st_size},
        )

    def list_sheets(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        **kwargs: Any,
    ) -> List[SheetMeta]:
        del secrets, kwargs
        target = _resolve_target_path(config)
        if not target.exists():
            raise FileNotFoundError(f"本地路径不存在: {target}")

        encoding = _resolve_encoding(config)
        if target.is_dir():
            metas: List[SheetMeta] = []
            for file_path in _discover_files(target):
                metas.append(
                    SheetMeta(
                        sheet_id=file_path.name,
                        title=file_path.name,
                        row_count=0,
                        col_count=0,
                    )
                )
            return metas

        ext = target.suffix.lower()
        if ext == ".xlsx":
            from ..strain_sheet_normalizer import (
                ALL_MATCHING_SHEETS_ID,
                ALL_STRAIN_SHEETS_ID,
                detect_matching_workbook_mode,
                is_matching_detail_sheet,
                is_matching_matrix_grid,
                is_matching_summary_sheet_title,
                is_strain_inventory_sheet,
                is_summary_sheet_title,
            )
            from .tencent_docs_browser import parse_xlsx_workbook_sheets

            sheets = parse_xlsx_workbook_sheets(target, source_url=None)
            raw_metas = [
                SheetMeta(
                    sheet_id=meta.title,
                    title=meta.title,
                    row_count=meta.row_count,
                    col_count=meta.col_count,
                )
                for meta, _ in sheets
            ]
            matching_mode = detect_matching_workbook_mode(sheets)
            matching_detail_sheets = [meta for meta, ds in sheets if is_matching_detail_sheet(meta.title, ds.headers)]
            matching_matrix_sheets = [meta for meta, ds in sheets if is_matching_matrix_grid(meta.title, ds.headers)]
            strain_sheets = [meta for meta, ds in sheets if is_strain_inventory_sheet(meta.title, ds.headers)]
            aggregates: List[SheetMeta] = []
            if len(sheets) > 1 and matching_mode == "matrix_workbook" and matching_matrix_sheets:
                aggregates.append(
                    SheetMeta(
                        sheet_id=ALL_MATCHING_SHEETS_ID,
                        title=f"全部分属配型矩阵合并 (共 {len(matching_matrix_sheets)} 表)",
                        row_count=sum(m.row_count for m in matching_matrix_sheets),
                        col_count=max((m.col_count for m in matching_matrix_sheets), default=0),
                    )
                )
            elif len(sheets) > 1 and matching_detail_sheets:
                aggregates.append(
                    SheetMeta(
                        sheet_id=ALL_MATCHING_SHEETS_ID,
                        title=f"全部分属配型明细合并 (自动跳过矩阵页，共 {len(matching_detail_sheets)} 表)",
                        row_count=sum(m.row_count for m in matching_detail_sheets),
                        col_count=max((m.col_count for m in matching_detail_sheets), default=0),
                    )
                )
            if len(sheets) > 1 and strain_sheets:
                aggregates.append(
                    SheetMeta(
                        sheet_id=ALL_STRAIN_SHEETS_ID,
                        title=f"全部菌株分表合并 (自动跳过编码汇总，共 {len(strain_sheets)} 表)",
                        row_count=sum(m.row_count for m in strain_sheets),
                        col_count=max((m.col_count for m in strain_sheets), default=0),
                    )
                )
            elif len(sheets) > 1 and matching_mode == "unknown" and not matching_detail_sheets:
                non_summary = [
                    meta
                    for meta, ds in sheets
                    if not is_summary_sheet_title(meta.title)
                    and not is_matching_summary_sheet_title(meta.title)
                    and ds.headers
                ]
                if non_summary:
                    aggregates.append(
                        SheetMeta(
                            sheet_id=ALL_STRAIN_SHEETS_ID,
                            title=f"全部菌株分表合并 (自动跳过编码汇总，共 {len(non_summary)} 表)",
                            row_count=sum(m.row_count for m in non_summary),
                            col_count=max((m.col_count for m in non_summary), default=0),
                        )
                    )
            if aggregates:
                return [*aggregates, *raw_metas]
            return raw_metas

        headers, rows, _ = self._load_non_xlsx_file(target, encoding)
        return [
            SheetMeta(
                sheet_id=target.name,
                title=target.stem,
                row_count=len(rows),
                col_count=len(headers),
            )
        ]

    def _load_non_xlsx_file(self, file_path: Path, encoding: str) -> Tuple[List[str], List[List[Any]], Any]:
        ext = file_path.suffix.lower()
        if ext == ".csv":
            headers, rows = _read_delimited_file(file_path, encoding, ",")
            return headers, rows, None
        if ext == ".tsv":
            headers, rows = _read_delimited_file(file_path, encoding, "\t")
            return headers, rows, None
        if ext == ".json":
            return _read_json_file(file_path, encoding)
        raise ValueError(f"不支持的文件格式: {ext}")

    def fetch_sheet(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        sheet_id: Optional[str] = None,
        **kwargs: Any,
    ) -> TabularDataset:
        del secrets, kwargs
        target = _resolve_target_path(config)
        if not target.exists():
            raise FileNotFoundError(f"本地路径不存在: {target}")

        encoding = _resolve_encoding(config)
        requested_sheet = (sheet_id or str(config.get("sheet_name") or "").strip()) or None

        if target.is_dir():
            files = _discover_files(target)
            if not files:
                return TabularDataset(headers=[], rows=[], source_label=str(target))
            chosen = files[0]
            if requested_sheet:
                candidate = (target / requested_sheet).resolve()
                candidate.relative_to(target)
                if not candidate.is_file():
                    raise FileNotFoundError(f"目录中不存在指定文件: {requested_sheet}")
                chosen = candidate
            return self._read_single_file(chosen, encoding, sheet_name=None)

        return self._read_single_file(target, encoding, sheet_name=requested_sheet)

    def _read_single_file(
        self,
        file_path: Path,
        encoding: str,
        sheet_name: Optional[str],
    ) -> TabularDataset:
        ext = file_path.suffix.lower()
        if ext == ".xlsx":
            from ..strain_sheet_normalizer import (
                ALL_MATCHING_SHEETS_ID,
                ALL_STRAIN_SHEETS_ID,
                detect_matching_workbook_mode,
                extract_matching_workbook_dataset,
                is_matching_detail_sheet,
                is_matching_matrix_grid,
                merge_strain_workbook_sheets,
            )
            from .tencent_docs_browser import parse_xlsx_workbook_sheets

            sheets = parse_xlsx_workbook_sheets(file_path, source_url=None)
            if not sheets:
                return TabularDataset(headers=[], rows=[], source_label=file_path.name, source_url=None)
            if sheet_name == ALL_MATCHING_SHEETS_ID:
                merged = extract_matching_workbook_dataset(sheets, source_url=None)
                merged.source_label = f"{file_path.name}:{merged.source_label}"
                return merged
            if sheet_name == ALL_STRAIN_SHEETS_ID:
                merged = merge_strain_workbook_sheets(sheets, source_url=None)
                merged.source_label = f"{file_path.name}:{merged.source_label}"
                return merged
            if sheet_name:
                for meta, ds in sheets:
                    if meta.title == sheet_name or meta.sheet_id == sheet_name:
                        ds.source_label = f"{file_path.name}:{meta.title}"
                        if is_matching_matrix_grid(meta.title, ds.headers):
                            ds.raw_payload = {
                                "matching_pull_kind": "matrix_workbook",
                                "sheets": [{"title": meta.title, "headers": list(ds.headers), "rows": [list(r) for r in ds.rows]}],
                            }
                        return ds
                if sheet_name in {"配型明细", "配型矩阵"} and (
                    detect_matching_workbook_mode(sheets) != "unknown"
                    or any(is_matching_detail_sheet(meta.title, ds.headers) for meta, ds in sheets)
                ):
                    merged = extract_matching_workbook_dataset(sheets, source_url=None)
                    merged.source_label = f"{file_path.name}:{merged.source_label}"
                    return merged
            first_meta, first_ds = sheets[0]
            first_ds.source_label = f"{file_path.name}:{first_meta.title}"
            return first_ds

        headers, rows, raw_payload = self._load_non_xlsx_file(file_path, encoding)
        return TabularDataset(
            headers=headers,
            rows=rows,
            source_label=file_path.name,
            source_url=None,
            raw_payload=raw_payload,
        )
