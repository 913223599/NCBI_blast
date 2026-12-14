# -*- coding: utf-8 -*-
"""基因与基因组序列数据库管理模块。"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def _pick_field(data: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    """按优先级从字典中提取首个非 None 字段，避免误吞 0 或空字符串。"""
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def _compute_gc_content(sequence: str) -> Optional[float]:
    """根据碱基序列计算 GC 百分比（仅统计 A/T/U/G/C）。"""
    cleaned = re.sub(r"\s+", "", sequence or "").upper()
    if not cleaned:
        return None
    atgc_count = sum(1 for ch in cleaned if ch in {"A", "T", "U", "G", "C"})
    if atgc_count == 0:
        return None
    gc_count = sum(1 for ch in cleaned if ch in {"G", "C"})
    return round((gc_count / atgc_count) * 100.0, 2)


class SequenceDBManager:
    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        *,
        strain_db_path: Optional[str | Path] = None,
    ) -> None:
        from .db_paths import resolve_db_path

        self.db_path = Path(db_path) if db_path is not None else resolve_db_path("sequences.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._strain_db_path = Path(strain_db_path) if strain_db_path is not None else None
        self.logger = logging.getLogger(__name__)
        self._init_db()

    def _resolve_outbox_db_path(self) -> Optional[Path]:
        """仅当显式指定或同级 strain.db 存在时返回关联 Outbox 路径，避免污染纯单测目录。"""
        if self._strain_db_path is not None:
            return self._strain_db_path
        sibling = self.db_path.parent / "strain.db"
        if sibling.exists():
            return sibling
        return None

    def _init_db(self) -> None:
        """初始化基因序列数据库并幂等迁移扩展列。"""
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                cursor = conn.cursor()

                # 序列信息表
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sequences (
                        id TEXT PRIMARY KEY,
                        sample_id TEXT,       -- 关联的样本库 ID
                        sample_code TEXT,     -- 冗余存储菌株编号，方便跨库检索
                        seq_type TEXT,        -- 16S, WGS, ITS, etc.
                        title TEXT,           -- 序列名称/标题
                        sequence TEXT,        -- FASTA 内容
                        seq_len INTEGER,      -- 序列长度
                        gc_content REAL,      -- GC 含量百分比
                        metadata TEXT,        -- 测序引物、测序公司、质量评估等
                        added_at TEXT,
                        created_at TEXT
                    )
                    """
                )

                cursor.execute("PRAGMA table_info(sequences)")
                existing_cols = {row[1] for row in cursor.fetchall()}
                for col_name, col_type in (
                    ("gc_content", "REAL"),
                    ("created_at", "TEXT"),
                ):
                    if col_name not in existing_cols:
                        cursor.execute(f"ALTER TABLE sequences ADD COLUMN {col_name} {col_type}")

                # 索引优化，方便通过样本 ID 快速查询
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_sample_id ON sequences(sample_id)")
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_sample_code ON sequences(sample_code)")

                conn.commit()
            self.logger.info("Sequence database initialized at %s", self.db_path)
        except Exception as exc:
            self.logger.error("Failed to initialize sequence database: %s", exc)

    def save_sequence(self, seq_data: Dict[str, Any]) -> bool:
        """保存或更新序列，同时兼容 camelCase 与 snake_case 字段命名。"""
        try:
            now = datetime.now().isoformat()
            seq_id = _pick_field(seq_data, "id")
            if not seq_id:
                seq_id = f"seq_{uuid.uuid4().hex[:12]}"

            sample_id = _pick_field(seq_data, "sample_id", "sampleId")
            sample_code = _pick_field(seq_data, "sample_code", "sampleCode")
            seq_type = _pick_field(seq_data, "seq_type", "seqType")
            title = _pick_field(seq_data, "title", "name")
            raw_sequence = _pick_field(seq_data, "sequence", default="")
            sequence = str(raw_sequence) if raw_sequence is not None else ""

            raw_seq_len = _pick_field(seq_data, "seq_len", "seqLen")
            if raw_seq_len is None:
                seq_len = len(re.sub(r"\s+", "", sequence))
            else:
                seq_len = int(raw_seq_len)

            raw_gc = _pick_field(seq_data, "gc_content", "gcContent")
            gc_content: Optional[float]
            if raw_gc is not None and raw_gc != "":
                gc_content = float(raw_gc)
            else:
                gc_content = _compute_gc_content(sequence)

            raw_meta = _pick_field(seq_data, "metadata", default={})
            if isinstance(raw_meta, str):
                metadata_str = raw_meta
            else:
                metadata_str = json.dumps(raw_meta or {}, ensure_ascii=False)

            created_at = _pick_field(seq_data, "created_at", "createdAt", "added_at", "addedAt", default=now)
            added_at = _pick_field(seq_data, "added_at", "addedAt", "created_at", "createdAt", default=created_at)

            with closing(sqlite3.connect(self.db_path)) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT OR REPLACE INTO sequences (
                        id, sample_id, sample_code, seq_type, title,
                        sequence, seq_len, gc_content, metadata, added_at, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(seq_id),
                        sample_id,
                        sample_code,
                        seq_type,
                        title,
                        sequence,
                        seq_len,
                        gc_content,
                        metadata_str,
                        added_at,
                        created_at,
                    ),
                )
                conn.commit()
            outbox_db = self._resolve_outbox_db_path()
            if outbox_db is not None:
                from .services.cloud_db import write_hooks

                targets = write_hooks.record_sequence_upsert(
                    {
                        "id": str(seq_id),
                        "sample_id": sample_id,
                        "sample_code": sample_code,
                        "seq_type": seq_type,
                        "title": title,
                        "sequence": sequence,
                        "seq_len": seq_len,
                        "gc_content": gc_content,
                        "metadata": metadata_str,
                        "added_at": added_at,
                        "created_at": created_at,
                    },
                    outbox_db_path=outbox_db,
                )
                write_hooks.emit_after_commit(targets)
            return True
        except Exception as exc:
            self.logger.error("Error saving sequence: %s", exc)
            return False

    def load_sequences_by_sample(self, sample_id: str) -> List[Dict[str, Any]]:
        """查询特定样本关联的所有序列。"""
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM sequences WHERE sample_id = ?", (sample_id,))
                return [self._row_to_dict(row) for row in cursor.fetchall()]
        except Exception as exc:
            self.logger.error("Error loading sequences for sample %s: %s", sample_id, exc)
            return []

    def search_sequences(self, keyword: str) -> List[Dict[str, Any]]:
        """跨库检索：通过关键字（编号、类型、标题）搜索序列。"""
        try:
            with closing(sqlite3.connect(self.db_path)) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                query = f"%{keyword}%"
                cursor.execute(
                    """
                    SELECT * FROM sequences
                    WHERE sample_code LIKE ? OR title LIKE ? OR seq_type LIKE ?
                    """,
                    (query, query, query),
                )
                return [self._row_to_dict(row) for row in cursor.fetchall()]
        except Exception as exc:
            self.logger.error("Error searching sequences: %s", exc)
            return []

    def delete_sequence(self, seq_id: str) -> bool:
        """删除单条序列记录。"""
        try:
            old_row: Optional[Tuple[Any, Any, Any]] = None
            deleted = False
            with closing(sqlite3.connect(self.db_path)) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id, sample_id, sample_code FROM sequences WHERE id = ?",
                    (seq_id,),
                )
                old_row = cursor.fetchone()
                cursor.execute("DELETE FROM sequences WHERE id = ?", (seq_id,))
                deleted = cursor.rowcount > 0
                conn.commit()
            outbox_db = self._resolve_outbox_db_path()
            if deleted and old_row is not None and outbox_db is not None:
                from .services.cloud_db import write_hooks

                targets = write_hooks.record_sequence_delete(
                    str(old_row[0]),
                    sample_id=str(old_row[1] or ""),
                    sample_code=str(old_row[2] or ""),
                    outbox_db_path=outbox_db,
                )
                write_hooks.emit_after_commit(targets)
            return True
        except Exception as exc:
            self.logger.error("Error deleting sequence: %s", exc)
            return False

    def delete_sequences_by_sample(self, sample_id: str) -> bool:
        """按样本 ID 清理关联序列。"""
        try:
            old_rows: List[Tuple[Any, Any, Any]] = []
            with closing(sqlite3.connect(self.db_path)) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id, sample_id, sample_code FROM sequences WHERE sample_id = ?",
                    (sample_id,),
                )
                old_rows = cursor.fetchall()
                cursor.execute("DELETE FROM sequences WHERE sample_id = ?", (sample_id,))
                conn.commit()
            outbox_db = self._resolve_outbox_db_path()
            if old_rows and outbox_db is not None:
                from .services.cloud_db import write_hooks

                all_targets: List[str] = []
                for row in old_rows:
                    all_targets.extend(
                        write_hooks.record_sequence_delete(
                            str(row[0]),
                            sample_id=str(row[1] or ""),
                            sample_code=str(row[2] or ""),
                            outbox_db_path=outbox_db,
                        )
                    )
                write_hooks.emit_after_commit(all_targets)
            return True
        except Exception as exc:
            self.logger.error("Error deleting sequences for sample %s: %s", sample_id, exc)
            return False

    def _row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        raw_meta = row["metadata"] if "metadata" in row.keys() else "{}"
        parsed_meta: Dict[str, Any] = {}
        if raw_meta:
            try:
                loaded = json.loads(raw_meta)
                if isinstance(loaded, dict):
                    parsed_meta = loaded
            except Exception as exc:
                self.logger.warning("解析序列 metadata JSON 失败 (id=%s): %s", row["id"], exc)

        added_at = row["added_at"]
        created_at = row["created_at"] if "created_at" in row.keys() and row["created_at"] else added_at
        gc_content = row["gc_content"] if "gc_content" in row.keys() else None

        return {
            "id": row["id"],
            "sampleId": row["sample_id"],
            "sampleCode": row["sample_code"],
            "seqType": row["seq_type"],
            "title": row["title"],
            "sequence": row["sequence"],
            "seqLen": row["seq_len"],
            "gcContent": gc_content,
            "metadata": parsed_meta,
            "addedAt": added_at,
            "createdAt": created_at,
        }


_sequence_db_manager: Optional[SequenceDBManager] = None


def get_sequence_db_manager() -> SequenceDBManager:
    global _sequence_db_manager
    if _sequence_db_manager is None:
        _sequence_db_manager = SequenceDBManager()
    return _sequence_db_manager
