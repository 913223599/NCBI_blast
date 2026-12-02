# -*- coding: utf-8 -*-
"""
批量标签数据解析、自增序列号生成与分片断点落盘管理 (CheckpointManager)。
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .config import CHECKPOINT_DIR


def _read_tabular_matrix(path: Path) -> tuple[List[str], List[List[str]]]:
    """读取 .csv / .xlsx / .xls 为 (表头列名, 数据行矩阵)，避免常规格式触发 pandas/pyarrow 加载。"""
    suffix = path.suffix.lower()
    raw_rows: List[List[str]] = []

    if suffix == ".csv":
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = path.read_text(encoding="utf-8")
        reader = csv.reader(io.StringIO(text))
        for row in reader:
            if not row:
                continue
            raw_rows.append(["" if cell is None else str(cell) for cell in row])
    elif suffix == ".xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            if ws is not None:
                for row in ws.iter_rows(values_only=True):
                    raw_rows.append(["" if cell is None else str(cell) for cell in row])
        finally:
            wb.close()
    elif suffix == ".xls":
        import pandas as pd

        df = pd.read_excel(path, dtype=str).fillna("")
        columns = [str(col) for col in df.columns]
        data_rows = [[str(cell) for cell in row] for row in df.to_numpy().tolist()]
        return columns, data_rows
    else:
        raise ValueError("仅支持 .xlsx, .xls 或 .csv 格式文件")

    if not raw_rows:
        return [], []

    columns = raw_rows[0]
    col_count = len(columns)
    data_rows: List[List[str]] = []
    for row in raw_rows[1:]:
        normalized = list(row[:col_count])
        if len(normalized) < col_count:
            normalized.extend([""] * (col_count - len(normalized)))
        data_rows.append(normalized)

    return columns, data_rows


class BatchProcessor:
    """批量数据生成与文件表格解析。"""

    @staticmethod
    def generate_serial_sequence(
        prefix: str = "SN-",
        start_num: int = 1,
        count: int = 10,
        step: int = 1,
        digits: int = 4,
        suffix: str = "",
        extra_fields: Optional[Dict[str, Any]] = None,
    ) -> Iterator[Dict[str, Any]]:
        """流式生成自增序列号数据字典。"""
        extra = dict(extra_fields or {})
        safe_digits = max(1, int(digits))
        for idx in range(max(0, int(count))):
            num = int(start_num) + (idx * int(step))
            serial_str = f"{prefix}{num:0{safe_digits}d}{suffix}"
            yield {
                "serial_no": serial_str,
                "sn": serial_str,
                "vial_id": serial_str,
                "code": serial_str,
                "index": idx + 1,
                **extra,
            }

    @staticmethod
    def parse_file_to_records(file_path: Path | str) -> List[Dict[str, Any]]:
        """解析 Excel (.xlsx/.xls) 或 CSV 文件为结构化记录列表（强制 UTF-8，支持前向填充与递增补齐）。"""
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"文件不存在: {path}")

        columns, data_rows = _read_tabular_matrix(path)
        if not columns or not data_rows:
            return []

        inherit_keywords = (
            "name",
            "latin_name",
            "date",
            "passage",
            "location",
            "inspector",
            "batch",
            "model",
            "title",
            "user",
            "sku",
            "price",
            "mat_name",
            "lot_no",
            "qty",
            "qc",
        )
        for col_idx, col in enumerate(columns):
            col_str = col.strip()
            col_lower = col_str.lower()
            if any(k in col_lower for k in inherit_keywords) or any(
                zh in col_str for zh in ("名称", "日期", "批次", "代数", "位置")
            ):
                if data_rows[0][col_idx] == "":
                    continue
                last_non_empty = data_rows[0][col_idx]
                for row in data_rows[1:]:
                    if row[col_idx] == "":
                        row[col_idx] = last_non_empty
                    else:
                        last_non_empty = row[col_idx]

        for col_idx, col in enumerate(columns):
            col_str = col.strip()
            if not (any(k in col_str.lower() for k in ("vial", "code", "sn")) or "编号" in col_str):
                continue
            first_val = data_rows[0][col_idx]
            if first_val == "" or len(data_rows) <= 1:
                continue
            if all(row[col_idx] == "" for row in data_rows[1:]):
                match = re.search(r"(\d+)$", first_val)
                if match:
                    num_str = match.group(1)
                    prefix_str = first_val[: match.start()]
                    start_n = int(num_str)
                    digits_len = len(num_str)
                    for r_idx in range(1, len(data_rows)):
                        data_rows[r_idx][col_idx] = f"{prefix_str}{start_n + r_idx:0{digits_len}d}"

        return [
            {columns[i]: row[i] for i in range(len(columns))}
            for row in data_rows
        ]


class CheckpointManager:
    """分片落盘与断点保护管理器。"""

    def __init__(
        self,
        task_id: Optional[str] = None,
        checkpoint_dir: Optional[Path] = None,
    ) -> None:
        self.task_id = task_id or str(uuid.uuid4())[:8]
        base_dir = checkpoint_dir or CHECKPOINT_DIR
        self.task_dir = base_dir / self.task_id
        self.task_dir.mkdir(parents=True, exist_ok=True)
        self.meta_file = self.task_dir / "meta.json"

    def init_task(
        self,
        total_items: int,
        chunk_size: int,
        template_id: str = "default",
    ) -> None:
        meta = {
            "task_id": self.task_id,
            "template_id": template_id,
            "total_items": total_items,
            "chunk_size": chunk_size,
            "created_at": time.time(),
            "status": "in_progress",
            "processed_chunks": 0,
        }
        self.meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    def save_chunk(self, chunk_index: int, records: List[Dict[str, Any]]) -> Path:
        chunk_file = self.task_dir / f"chunk_{chunk_index:04d}.json"
        chunk_file.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        return chunk_file

    def read_chunk(self, chunk_index: int) -> Optional[List[Dict[str, Any]]]:
        chunk_file = self.task_dir / f"chunk_{chunk_index:04d}.json"
        if chunk_file.is_file():
            return json.loads(chunk_file.read_text(encoding="utf-8"))
        return None

    def update_progress(self, processed_chunks: int, status: str = "in_progress") -> None:
        if not self.meta_file.is_file():
            return
        meta = json.loads(self.meta_file.read_text(encoding="utf-8"))
        meta["processed_chunks"] = processed_chunks
        meta["status"] = status
        meta["updated_at"] = time.time()
        self.meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
