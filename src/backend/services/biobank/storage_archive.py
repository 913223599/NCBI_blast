# -*- coding: utf-8 -*-
"""
菌毒种库本地资料与实验附件安全归档服务 (`BiobankArchiveService`)：
- 扩展名白名单与 50MB 单文件上限校验
- 文件名清洗、SHA-256 校验和落盘、相对路径入库
- 二次 resolve().is_relative_to(base_dir.resolve()) 防路径穿越读取与容错清理
"""
from __future__ import annotations

import hashlib
import logging
import mimetypes
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from .schema import ensure_biobank_schema

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS: FrozenSet[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".tif",
        ".tiff",
        ".pdf",
        ".xlsx",
        ".xls",
        ".csv",
        ".tsv",
        ".txt",
        ".json",
    }
)
ALLOWED_ENTITY_TYPES: FrozenSet[str] = frozenset({"sample", "panel", "assay"})
MAX_ATTACHMENT_BYTES: int = 50 * 1024 * 1024

_SAFE_CHAR_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")
_SAFE_ENTITY_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{1,128}$")


def _default_storage_dir() -> Path:
    from ...db_paths import resolve_storage_subdir

    return resolve_storage_subdir("biobank", "attachments")


def _sanitize_filename(raw_name: str) -> Tuple[str, str]:
    """清洗上传文件名并验证扩展名白名单，返回 (safe_filename, ext_lower)。"""
    base_name = Path((raw_name or "").replace("\\", "/")).name.strip()
    if not base_name:
        raise ValueError("附件文件名不能为空")

    cleaned = _SAFE_CHAR_RE.sub("_", base_name).lstrip(".")
    if not cleaned:
        raise ValueError("附件文件名无效")

    ext = Path(cleaned).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"不支持的附件扩展名: {ext or '无'}")
    return cleaned, ext


def _sanitize_entity_id(entity_id: str) -> str:
    clean_id = (entity_id or "").strip()
    if not clean_id or ".." in clean_id or not _SAFE_ENTITY_ID_RE.match(clean_id):
        raise ValueError(f"非法的实体标识: {entity_id}")
    return clean_id


class BiobankArchiveService:
    """本地附件安全归档、索引查询与防穿越文件解析服务。"""

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        storage_dir: Optional[str | Path] = None,
    ) -> None:
        from ...db_paths import resolve_default_db_path

        self.db_path = Path(db_path) if db_path is not None else resolve_default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.base_dir = Path(storage_dir) if storage_dir is not None else _default_storage_dir()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS phage_host_assays (
                    id TEXT PRIMARY KEY,
                    phage_sample_id TEXT NOT NULL,
                    host_strain_id TEXT,
                    host_name TEXT NOT NULL,
                    host_species TEXT,
                    assay_type TEXT NOT NULL DEFAULT 'spot',
                    lysis_score INTEGER DEFAULT 0,
                    eop REAL,
                    spot_grade TEXT,
                    plaque_diameter_mm REAL,
                    halo_diameter_mm REAL,
                    moi REAL,
                    assay_date TEXT,
                    operator TEXT,
                    notes TEXT,
                    created_at TEXT,
                    updated_at TEXT
                )
                """
            )
            ensure_biobank_schema(cursor)
            conn.commit()

    @staticmethod
    def _row_to_attachment(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "entity_type": row["entity_type"],
            "entity_id": row["entity_id"],
            "file_name": row["file_name"],
            "file_ext": row["file_ext"],
            "mime_type": row["mime_type"],
            "size_bytes": int(row["size_bytes"] or 0),
            "sha256": row["sha256"],
            "relative_path": row["relative_path"],
            "notes": row["notes"],
            "created_at": row["created_at"],
        }

    def save_attachment(
        self,
        entity_type: str,
        entity_id: str,
        file_name: str,
        content_bytes: bytes,
        notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        """校验扩展名、大小与路径安全后落盘，并写入 biobank_attachments 索引。"""
        clean_type = (entity_type or "").strip().lower()
        if clean_type not in ALLOWED_ENTITY_TYPES:
            raise ValueError(f"不支持的附件关联实体类型: {entity_type}")

        clean_entity_id = _sanitize_entity_id(entity_id)
        safe_name, ext = _sanitize_filename(file_name)

        if content_bytes is None:
            raise ValueError("附件内容不能为空")
        size_bytes = len(content_bytes)
        if size_bytes > MAX_ATTACHMENT_BYTES:
            raise ValueError(f"附件大小 ({size_bytes} bytes) 超出 50MB 上限")

        att_id = f"att_{uuid.uuid4().hex[:12]}"
        target_dir = (self.base_dir / clean_type / clean_entity_id).resolve()
        base_resolved = self.base_dir.resolve()
        if not target_dir.is_relative_to(base_resolved):
            raise ValueError("附件目标目录越界")
        target_dir.mkdir(parents=True, exist_ok=True)

        target_path = (target_dir / f"{att_id}_{safe_name}").resolve()
        if not target_path.is_relative_to(base_resolved):
            raise ValueError("附件落盘路径越界")

        target_path.write_bytes(content_bytes)
        sha256_hex = hashlib.sha256(content_bytes).hexdigest()
        mime_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        rel_path = target_path.relative_to(base_resolved).as_posix()
        now = datetime.now().isoformat()

        from ..cloud_db import write_hooks

        touched_targets: List[str] = []
        with closing(self._connect()) as conn:
            conn.execute(
                """
                INSERT INTO biobank_attachments (
                    id, entity_type, entity_id, file_name, file_ext,
                    mime_type, size_bytes, sha256, relative_path, notes, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    att_id,
                    clean_type,
                    clean_entity_id,
                    safe_name,
                    ext,
                    mime_type,
                    size_bytes,
                    sha256_hex,
                    rel_path,
                    notes,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM biobank_attachments WHERE id = ?", (att_id,)).fetchone()
            if row is not None:
                touched_targets = write_hooks.record_attachment_upsert_in_tx(conn, dict(row))
            conn.commit()

        if touched_targets:
            write_hooks.emit_after_commit(touched_targets)
        if row is None:
            raise RuntimeError(f"保存附件索引失败: {att_id}")
        return self._row_to_attachment(row)

    def list_attachments(
        self,
        entity_type: Optional[str] = None,
        entity_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """按实体类型或实体 ID 查询已归档附件清单。"""
        clauses: List[str] = []
        params: List[Any] = []
        if entity_type is not None and entity_type.strip():
            clauses.append("entity_type = ?")
            params.append(entity_type.strip().lower())
        if entity_id is not None and entity_id.strip():
            clauses.append("entity_id = ?")
            params.append(entity_id.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with closing(self._connect()) as conn:
            rows = conn.execute(
                f"SELECT * FROM biobank_attachments {where_sql} ORDER BY created_at DESC",
                tuple(params),
            ).fetchall()
            return [self._row_to_attachment(r) for r in rows]

    def resolve_attachment_file(self, attachment_id: str) -> Tuple[Path, Dict[str, Any]]:
        """执行二次路径穿越校验后，返回物理文件路径与附件元数据。"""
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM biobank_attachments WHERE id = ?", (attachment_id,)).fetchone()
        if row is None:
            raise LookupError(f"附件不存在: {attachment_id}")

        meta = self._row_to_attachment(row)
        base_resolved = self.base_dir.resolve()
        candidate = (base_resolved / str(meta["relative_path"])).resolve()
        if not candidate.is_relative_to(base_resolved):
            raise ValueError(f"非法附件路径，拒绝越界访问: {attachment_id}")
        if not candidate.is_file():
            raise FileNotFoundError(f"附件物理文件已丢失: {attachment_id}")
        return candidate, meta

    def delete_attachment(self, attachment_id: str) -> bool:
        """删除附件数据库索引并安全清理磁盘文件（文件缺失时记录日志但不崩溃）。"""
        from ..cloud_db import write_hooks

        touched_targets: List[str] = []
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM biobank_attachments WHERE id = ?", (attachment_id,)).fetchone()
            if row is None:
                return False
            row_dict = dict(row)
            rel_path = str(row_dict.get("relative_path") or "")
            conn.execute("DELETE FROM biobank_attachments WHERE id = ?", (attachment_id,))
            touched_targets = write_hooks.record_attachment_delete_in_tx(conn, row_dict)
            conn.commit()
        if touched_targets:
            write_hooks.emit_after_commit(touched_targets)

        if rel_path:
            base_resolved = self.base_dir.resolve()
            candidate = (base_resolved / rel_path).resolve()
            if candidate.is_relative_to(base_resolved):
                if candidate.is_file():
                    try:
                        candidate.unlink()
                    except OSError as exc:
                        logger.warning("删除附件磁盘文件失败 (%s): %s", candidate, exc)
                else:
                    logger.info("删除附件索引时磁盘文件已不存在: %s", candidate)
            else:
                logger.warning("跳过删除越界附件路径: %s", rel_path)
        return True
