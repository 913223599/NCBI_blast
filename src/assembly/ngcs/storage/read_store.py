# -*- coding: utf-8 -*-
"""NGCS 高性能 SQLite + 内存缓存 ReadStore。"""
from __future__ import annotations

import logging
import os
import sqlite3
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("Assembly.NGCS.ReadStore")


class SQLiteBackend:
    def __init__(self, db_path: str) -> None:
        self.db_path: str = db_path
        self.conn: Optional[sqlite3.Connection] = None
        self.cursor: Optional[sqlite3.Cursor] = None

    def connect(self) -> Tuple[sqlite3.Connection, sqlite3.Cursor]:
        if self.conn is None or self.cursor is None:
            parent_dir = os.path.dirname(os.path.abspath(self.db_path))
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
            self.conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30.0)
            self.cursor = self.conn.cursor()
            self.cursor.execute("PRAGMA journal_mode = WAL")
            self.cursor.execute("PRAGMA synchronous = OFF")
            self.cursor.execute("PRAGMA temp_store = MEMORY")
            self.cursor.execute("PRAGMA cache_size = -64000")
            self.cursor.execute("CREATE TABLE IF NOT EXISTS reads (id TEXT PRIMARY KEY, seq TEXT)")
            self.conn.commit()
        return self.conn, self.cursor

    def get(self, read_id: str) -> Optional[str]:
        _, cursor = self.connect()
        cursor.execute("SELECT seq FROM reads WHERE id = ?", (read_id,))
        res = cursor.fetchone()
        return str(res[0]) if res else None

    def get_many(self, read_ids: Sequence[str]) -> Dict[str, str]:
        _, cursor = self.connect()
        res: Dict[str, str] = {}
        chunk_sz = 500
        for i in range(0, len(read_ids), chunk_sz):
            chunk = list(read_ids[i : i + chunk_sz])
            placeholders = ",".join("?" * len(chunk))
            cursor.execute(f"SELECT id, seq FROM reads WHERE id IN ({placeholders})", chunk)
            for r_id, s in cursor.fetchall():
                res[str(r_id)] = str(s)
        return res

    def put(self, read_id: str, seq: str) -> None:
        conn, cursor = self.connect()
        cursor.execute("INSERT OR REPLACE INTO reads (id, seq) VALUES (?, ?)", (read_id, seq))
        conn.commit()

    def get_all_ids(self) -> List[str]:
        _, cursor = self.connect()
        cursor.execute("SELECT id FROM reads ORDER BY id ASC")
        return [str(row[0]) for row in cursor.fetchall()]

    def put_many(self, batch: Iterable[Tuple[str, str]]) -> None:
        conn, cursor = self.connect()
        cursor.execute("CREATE TABLE IF NOT EXISTS reads (id TEXT PRIMARY KEY, seq TEXT)")
        cursor.executemany("INSERT OR REPLACE INTO reads (id, seq) VALUES (?, ?)", list(batch))
        conn.commit()

    def close(self) -> None:
        if self.cursor is not None:
            try:
                self.cursor.close()
            except sqlite3.Error as exc:
                logger.debug("关闭 ReadStore cursor 异常 (%s): %s", self.db_path, exc)
            self.cursor = None
        if self.conn is not None:
            try:
                self.conn.close()
            except sqlite3.Error as exc:
                logger.debug("关闭 ReadStore connection 异常 (%s): %s", self.db_path, exc)
            self.conn = None


class ReadStore:
    def __init__(self, path: str, backend: str = "sqlite") -> None:
        self.path = path
        self.backend_type = backend
        self._backend: Optional[SQLiteBackend] = None
        self._cache: Dict[str, str] = {}
        self._cache_size = 500000

    def _get_backend(self) -> SQLiteBackend:
        if self._backend is None:
            self._backend = SQLiteBackend(self.path)
        return self._backend

    def get(self, read_id: str) -> Optional[str]:
        if read_id in self._cache:
            return self._cache[read_id]
        seq = self._get_backend().get(read_id)
        if seq is not None and len(self._cache) < self._cache_size:
            self._cache[read_id] = seq
        return seq

    def get_many(self, read_ids: Sequence[str]) -> Dict[str, str]:
        res: Dict[str, str] = {}
        missing: List[str] = []
        for rid in read_ids:
            if rid in self._cache:
                res[rid] = self._cache[rid]
            else:
                missing.append(rid)
        if missing:
            b_res = self._get_backend().get_many(missing)
            res.update(b_res)
            if len(self._cache) < self._cache_size:
                self._cache.update(b_res)
        return res

    def put(self, read_id: str, seq: str) -> None:
        self._get_backend().put(read_id, seq)
        if len(self._cache) < self._cache_size:
            self._cache[read_id] = seq

    def put_many(self, batch: Sequence[Tuple[str, str]]) -> None:
        self._get_backend().put_many(batch)
        for rid, seq in batch:
            if len(self._cache) < self._cache_size:
                self._cache[rid] = seq

    def get_all_ids(self) -> List[str]:
        return self._get_backend().get_all_ids()

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None
        self._cache.clear()
