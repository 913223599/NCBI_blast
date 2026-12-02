# -*- coding: utf-8 -*-
"""
批量标签数据解析、自增序列号生成与分片断点落盘管理 (CheckpointManager)。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .config import CHECKPOINT_DIR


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
        import pandas as pd

        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"文件不存在: {path}")

        suffix = path.suffix.lower()
        if suffix in (".xlsx", ".xls"):
            df = pd.read_excel(path, dtype=str)
        elif suffix == ".csv":
            try:
                df = pd.read_csv(path, encoding="utf-8", dtype=str)
            except UnicodeDecodeError:
                df = pd.read_csv(path, encoding="utf-8-sig", dtype=str)
        else:
            raise ValueError("仅支持 .xlsx, .xls 或 .csv 格式文件")

        df = df.fillna("")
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
        for col in df.columns:
            col_str = str(col).strip()
            col_lower = col_str.lower()
            if any(k in col_lower for k in inherit_keywords) or any(
                zh in col_str for zh in ("名称", "日期", "批次", "代数", "位置")
            ):
                series = df[col].replace("", None)
                if not series.empty and series.iloc[0] is not None:
                    df[col] = series.ffill().fillna("")

        vial_cols = [
            c
            for c in df.columns
            if any(k in str(c).lower() for k in ("vial", "code", "sn")) or "编号" in str(c)
        ]
        for v_col in vial_cols:
            if df[v_col].empty or df[v_col].iloc[0] == "":
                continue
            vals = list(df[v_col])
            if len(vals) > 1 and all(v == "" for v in vals[1:]):
                match = re.search(r"(\d+)$", str(vals[0]))
                if match:
                    num_str = match.group(1)
                    prefix_str = str(vals[0])[: match.start()]
                    start_n = int(num_str)
                    digits_len = len(num_str)
                    for r_idx in range(1, len(vals)):
                        vals[r_idx] = f"{prefix_str}{start_n + r_idx:0{digits_len}d}"
                    df[v_col] = vals

        return [
            {str(k): v for k, v in rec.items()}
            for rec in df.to_dict(orient="records")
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
