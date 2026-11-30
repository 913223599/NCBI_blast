# -*- coding: utf-8 -*-
"""
BLAST 序列指纹标签缓存管理器 (BlastLabelCache)

基于序列内容 MD5 哈希提供 SQLite 持久化标签与物种归属缓存，
替代原 src/workbench/models/annotation_manager.py 中的持久化逻辑。
"""
from __future__ import annotations

import hashlib
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


class BlastLabelCache:
    """基于序列内容 MD5 哈希的 BLAST 结果标签缓存管理器。"""

    _instance: Optional["BlastLabelCache"] = None

    def __new__(cls) -> "BlastLabelCache":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init_manager()
        return cls._instance

    def _init_manager(self) -> None:
        self.root_dir = Path(__file__).resolve().parents[2]
        self.db_path = self.root_dir / "results" / "annotations_v2.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS annotations (
                    sequence_hash TEXT PRIMARY KEY,
                    last_known_id TEXT,
                    custom_label TEXT,
                    blast_identity TEXT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_known_id ON annotations(last_known_id)"
            )

    @staticmethod
    def generate_hash(sequence: str) -> str:
        """计算生物序列的规范化 MD5 内容指纹。"""
        clean_seq = "".join(sequence.split()).upper().replace("-", "")
        return hashlib.md5(clean_seq.encode("utf-8")).hexdigest()

    def get_annotations_by_hashes(self, hashes: List[str]) -> Dict[str, str]:
        """按序列内容哈希批量获取已缓存标签或物种归属。"""
        results: Dict[str, str] = {}
        if not hashes:
            return results

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            placeholders = ",".join(["?"] * len(hashes))
            cursor = conn.execute(
                f"SELECT * FROM annotations WHERE sequence_hash IN ({placeholders})",
                hashes,
            )
            for row in cursor.fetchall():
                label = row["custom_label"] or row["blast_identity"]
                if label:
                    results[row["sequence_hash"]] = label
        return results

    def update_annotation(
        self,
        sequence_hash: str,
        last_known_id: Optional[str] = None,
        custom_label: Optional[str] = None,
        blast_identity: Optional[str] = None,
    ) -> None:
        """按序列内容哈希更新或插入标签缓存记录。"""
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                INSERT INTO annotations (sequence_hash, last_known_id, custom_label, blast_identity)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(sequence_hash) DO UPDATE SET
                    last_known_id = COALESCE(?, annotations.last_known_id),
                    custom_label = COALESCE(?, annotations.custom_label),
                    blast_identity = COALESCE(?, annotations.blast_identity),
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    sequence_hash,
                    last_known_id,
                    custom_label,
                    blast_identity,
                    last_known_id,
                    custom_label,
                    blast_identity,
                ),
            )


def get_blast_label_cache() -> BlastLabelCache:
    """获取进程级 BlastLabelCache 单例。"""
    return BlastLabelCache()
