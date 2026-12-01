# -*- coding: utf-8 -*-
"""
剪贴板/粘贴表格连接器 (ClipboardTabularConnector, plugin_id="clipboard_tabular")。

零门槛免认证连接器，支持从调用参数 `raw_text` 或配置 `cached_text` 解析
TSV（Excel/WPS/腾讯文档直接复制）、CSV 与 Markdown 表格文本。
"""
from __future__ import annotations

import csv
import io
import re
from typing import Any, Dict, List, Optional, Tuple

from .base import (
    BaseDocConnector,
    ConfigFieldSchema,
    ConnectionTestResult,
    ConnectorManifest,
    SheetMeta,
    TabularDataset,
)

_MD_SEPARATOR_RE = re.compile(r"^[\s|:-]+$")


def _is_markdown_table(lines: List[str]) -> bool:
    if len(lines) < 2:
        return False
    first = lines[0].strip()
    second = lines[1].strip()
    if "|" not in first or "|" not in second:
        return False
    return "-" in second and bool(_MD_SEPARATOR_RE.match(second))


def _split_markdown_row(line: str) -> List[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _parse_clipboard_text(raw_text: str, delimiter_mode: str = "auto") -> Tuple[List[str], List[List[Any]]]:
    cleaned = (raw_text or "").strip("\r\n")
    if not cleaned.strip():
        return [], []

    non_empty_lines = [ln for ln in cleaned.splitlines() if ln.strip()]
    if not non_empty_lines:
        return [], []

    if delimiter_mode == "auto" and _is_markdown_table(non_empty_lines):
        headers = _split_markdown_row(non_empty_lines[0])
        width = len(headers)
        rows: List[List[Any]] = []
        for ln in non_empty_lines[2:]:
            if _MD_SEPARATOR_RE.match(ln.strip()):
                continue
            cells = _split_markdown_row(ln)
            rows.append(cells[:width] + [""] * max(0, width - len(cells)))
        return headers, rows

    if delimiter_mode == "tab":
        sep = "\t"
    elif delimiter_mode == "comma":
        sep = ","
    else:
        sep = "\t" if "\t" in non_empty_lines[0] else ","

    reader = csv.reader(io.StringIO("\n".join(non_empty_lines)), delimiter=sep)
    parsed = [list(row) for row in reader if any(str(cell).strip() for cell in row)]
    if not parsed:
        return [], []

    headers = [str(cell).strip() for cell in parsed[0]]
    width = len(headers)
    rows = [row[:width] + [""] * max(0, width - len(row)) for row in parsed[1:]]
    return headers, rows


class ClipboardTabularConnector(BaseDocConnector):
    """剪贴板与在线表格快速粘贴解析连接器。"""

    @property
    def manifest(self) -> ConnectorManifest:
        return ConnectorManifest(
            plugin_id="clipboard_tabular",
            name="剪贴板表格粘贴",
            version="1.0.0",
            description="免认证零门槛，直接解析从腾讯文档/WPS/Excel 复制的 TSV、CSV 或 Markdown 表格",
            category="clipboard",
            auth_type="none",
            capabilities=["test_connection", "list_sheets", "fetch_sheet"],
            optional_dependencies=[],
            source_kind="builtin",
            config_schema=[
                ConfigFieldSchema(
                    key="source_doc_url",
                    label="源文档共享链接 (可选溯源)",
                    field_type="url",
                    required=False,
                    placeholder="https://docs.qq.com/sheet/...",
                ),
                ConfigFieldSchema(
                    key="delimiter",
                    label="分隔符识别策略",
                    field_type="select",
                    required=False,
                    default="auto",
                    options=[
                        {"label": "自动识别 (TSV / CSV / Markdown)", "value": "auto"},
                        {"label": "制表符 (TSV)", "value": "tab"},
                        {"label": "逗号 (CSV)", "value": "comma"},
                    ],
                ),
                ConfigFieldSchema(
                    key="cached_text",
                    label="默认表格文本缓存 (可选)",
                    field_type="textarea",
                    required=False,
                    placeholder="在此粘贴表格数据，或于预览/同步时临时粘贴",
                ),
            ],
        )

    def test_connection(self, config: Dict[str, Any], secrets: Dict[str, str]) -> ConnectionTestResult:
        del secrets
        cached = str(config.get("cached_text") or "").strip()
        if not cached:
            return ConnectionTestResult(
                ok=True,
                message="剪贴板连接器就绪（当前无缓存文本，可在预览或同步时直接粘贴表格）",
                details={"has_cached_text": False},
            )
        delimiter = str(config.get("delimiter") or "auto")
        headers, rows = _parse_clipboard_text(cached, delimiter)
        return ConnectionTestResult(
            ok=True,
            message=f"已解析缓存表格：{len(headers)} 列 x {len(rows)} 行",
            details={"has_cached_text": True, "col_count": len(headers), "row_count": len(rows)},
        )

    def list_sheets(self, config: Dict[str, Any], secrets: Dict[str, str]) -> List[SheetMeta]:
        del secrets
        cached = str(config.get("cached_text") or "").strip()
        delimiter = str(config.get("delimiter") or "auto")
        headers, rows = _parse_clipboard_text(cached, delimiter) if cached else ([], [])
        return [
            SheetMeta(
                sheet_id="clipboard",
                title="剪贴板粘贴表格",
                row_count=len(rows),
                col_count=len(headers),
            )
        ]

    def fetch_sheet(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        sheet_id: Optional[str] = None,
        **kwargs: Any,
    ) -> TabularDataset:
        del secrets, sheet_id
        raw_text = kwargs.get("raw_text")
        text = str(raw_text if raw_text is not None else config.get("cached_text") or "")
        delimiter = str(config.get("delimiter") or "auto")
        source_url_raw = str(config.get("source_doc_url") or "").strip()
        source_url = source_url_raw or None

        if not text.strip():
            return TabularDataset(
                headers=[],
                rows=[],
                source_label="clipboard",
                source_url=source_url,
            )

        headers, rows = _parse_clipboard_text(text, delimiter)
        return TabularDataset(
            headers=headers,
            rows=rows,
            source_label="clipboard",
            source_url=source_url,
        )
