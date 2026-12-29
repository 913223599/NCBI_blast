# -*- coding: utf-8 -*-
"""跨平台单实例文件锁与 SQLite WAL 持久化任务/租约存储。"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional, Sequence

from .schemas import DEFAULT_LEASE_SECONDS, LEGACY_NAMES, TaskCreate


class InstanceLock:
    """跨平台单实例独占锁（Windows msvcrt / Unix fcntl）。"""

    def __init__(self, database: Path | str) -> None:
        self.path = Path(f"{database}.lock")
        self.handle: Any = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        if self.path.stat().st_size == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise RuntimeError("该数据库已被另一个网关实例使用，请勿重复启动。") from exc
        self.handle = handle

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None


class GatewayStore:
    """SQLite WAL 模式任务队列存储，支持幂等键、租约、取消/重试及中断恢复。"""

    def __init__(self, path: Path | str) -> None:
        self.path = str(Path(path).expanduser().resolve())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    model TEXT,
                    status TEXT NOT NULL,
                    result TEXT,
                    error TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    worker_id TEXT,
                    claim_token TEXT,
                    lease_until REAL,
                    deadline_at REAL,
                    retry_of TEXT,
                    idempotency_key TEXT,
                    request_digest TEXT,
                    started_at REAL
                );
                CREATE INDEX IF NOT EXISTS task_queue ON tasks(provider, status, created_at);
                CREATE UNIQUE INDEX IF NOT EXISTS task_idempotency ON tasks(idempotency_key);
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
            migrations = [
                ("deadline_at", "REAL"),
                ("retry_of", "TEXT"),
                ("idempotency_key", "TEXT"),
                ("request_digest", "TEXT"),
                ("started_at", "REAL"),
            ]
            for col_name, col_type in migrations:
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE tasks ADD COLUMN {col_name} {col_type}")
            conn.execute("UPDATE tasks SET deadline_at=? WHERE deadline_at IS NULL", (time.time() + 900,))
            for old_name, new_name in LEGACY_NAMES.items():
                conn.execute("UPDATE tasks SET provider=? WHERE provider=?", (new_name, old_name))

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(self.path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def public(row: sqlite3.Row) -> Dict[str, Any]:
        fields = (
            "id",
            "provider",
            "prompt",
            "model",
            "status",
            "result",
            "error",
            "created_at",
            "updated_at",
            "deadline_at",
            "retry_of",
            "started_at",
        )
        data: Dict[str, Any] = {k: row[k] for k in fields}
        data["execution_uncertain"] = row["started_at"] is not None and row["status"] in ("failed", "cancelled")
        return data

    def recover(self) -> int:
        """启动或退出自愈：将运行中任务标记为失败且不自动重发。"""
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE tasks SET status='failed', error='服务中断；任务可能已发送，请核对后显式重试', "
                "worker_id=NULL, claim_token=NULL, lease_until=NULL, updated_at=? "
                "WHERE status='running'",
                (time.time(),),
            )
            return int(cur.rowcount or 0)

    def expire(self) -> None:
        now = time.time()
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status='failed', error='任务超过截止时间', "
                "worker_id=NULL, claim_token=NULL, lease_until=NULL, updated_at=? "
                "WHERE status IN ('queued','running') AND deadline_at<=?",
                (now, now),
            )
            conn.execute(
                "UPDATE tasks SET status='failed', error='工作进程租约已过期；请核对后显式重试', "
                "worker_id=NULL, claim_token=NULL, lease_until=NULL, updated_at=? "
                "WHERE status='running' AND lease_until IS NOT NULL AND lease_until<=?",
                (now, now),
            )

    def create(
        self,
        spec: TaskCreate,
        retry_of: Optional[str] = None,
        connection: Optional[sqlite3.Connection] = None,
    ) -> Dict[str, Any]:
        now = time.time()
        task_id = uuid.uuid4().hex
        key = spec.idempotency_key
        digest = hashlib.sha256(
            json.dumps(
                {
                    "provider": spec.provider.lower(),
                    "prompt": spec.prompt,
                    "model": spec.model,
                    "timeout_seconds": spec.timeout_seconds,
                    "retry_of": retry_of,
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        def _insert(conn: sqlite3.Connection) -> Dict[str, Any]:
            existing = (
                conn.execute("SELECT * FROM tasks WHERE idempotency_key=?", (key,)).fetchone()
                if key
                else None
            )
            if existing is not None:
                if existing["request_digest"] != digest:
                    raise ValueError("idempotency_key 已用于其他请求")
                return self.public(existing)
            conn.execute(
                "INSERT INTO tasks(id,provider,prompt,model,status,created_at,updated_at,deadline_at,retry_of,idempotency_key,request_digest) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task_id,
                    spec.provider.lower(),
                    spec.prompt,
                    spec.model,
                    "queued",
                    now,
                    now,
                    now + spec.timeout_seconds,
                    retry_of,
                    key,
                    digest,
                ),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            assert row is not None
            return self.public(row)

        if connection is not None:
            return _insert(connection)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return _insert(conn)

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return self.public(row) if row is not None else None

    def list(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self.public(r) for r in rows]

    def cancel(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status='cancelled', updated_at=?, worker_id=NULL, claim_token=NULL, lease_until=NULL "
                "WHERE id=? AND status IN ('queued','running')",
                (time.time(), task_id),
            )
        return self.get(task_id)

    def claim(self, provider: str, worker_id: str) -> Optional[Dict[str, Any]]:
        self.expire()
        now = time.time()
        prov = provider.lower()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM tasks WHERE provider=? AND worker_id=? AND status='running' "
                "AND lease_until>? AND deadline_at>? ORDER BY created_at, id LIMIT 1",
                (prov, worker_id, now, now),
            ).fetchone()
            if existing is not None:
                return {
                    "id": existing["id"],
                    "prompt": existing["prompt"],
                    "model": existing["model"],
                    "provider": existing["provider"],
                    "claim_token": existing["claim_token"],
                    "lease_seconds": max(0.0, float(existing["lease_until"]) - now),
                    "deadline_at": existing["deadline_at"],
                }
            row = conn.execute(
                "SELECT * FROM tasks WHERE provider=? AND status='queued' ORDER BY created_at, id LIMIT 1",
                (prov,),
            ).fetchone()
            if row is None:
                return None
            token = secrets.token_urlsafe(32)
            conn.execute(
                "UPDATE tasks SET status='running', worker_id=?, claim_token=?, lease_until=?, updated_at=?, started_at=? "
                "WHERE id=?",
                (worker_id, token, now + DEFAULT_LEASE_SECONDS, now, now, row["id"]),
            )
            return {
                "id": row["id"],
                "prompt": row["prompt"],
                "model": row["model"],
                "provider": row["provider"],
                "claim_token": token,
                "lease_seconds": float(DEFAULT_LEASE_SECONDS),
                "deadline_at": row["deadline_at"],
            }

    def finish_lease(
        self,
        task_id: str,
        worker_id: str,
        token: str,
        action: str,
        value: Optional[str] = None,
    ) -> bool:
        self.expire()
        now = time.time()
        with self.connect() as conn:
            if action == "heartbeat":
                cur = conn.execute(
                    "UPDATE tasks SET lease_until=?, updated_at=? "
                    "WHERE id=? AND status='running' AND worker_id=? AND claim_token=? AND lease_until>?",
                    (now + DEFAULT_LEASE_SECONDS, now, task_id, worker_id, token, now),
                )
                return cur.rowcount == 1
            status = "succeeded" if action == "complete" else "failed"
            result, error = (value, None) if action == "complete" else (None, value)
            cur = conn.execute(
                "UPDATE tasks SET status=?, result=?, error=?, updated_at=?, lease_until=NULL "
                "WHERE id=? AND status='running' AND worker_id=? AND claim_token=? AND lease_until>?",
                (status, result, error, now, task_id, worker_id, token, now),
            )
            if cur.rowcount == 1:
                return True
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return bool(
                row
                and row["status"] == status
                and row["worker_id"] == worker_id
                and row["claim_token"] == token
                and row["result"] == result
                and row["error"] == error
            )

    def claim_local(self, worker_id: str, providers: Sequence[str]) -> Optional[Dict[str, Any]]:
        if not providers:
            return None
        now = time.time()
        placeholders = ",".join("?" for _ in providers)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                f"SELECT * FROM tasks WHERE provider IN ({placeholders}) AND status='queued' "
                "ORDER BY created_at, id LIMIT 1",
                tuple(providers),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE tasks SET status='running', worker_id=?, updated_at=?, started_at=? WHERE id=?",
                (worker_id, now, now, row["id"]),
            )
            return dict(row)

    def finish_local(
        self,
        task_id: str,
        worker_id: str,
        result: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        self.expire()
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status=?, result=?, error=?, updated_at=?, worker_id=NULL "
                "WHERE id=? AND status='running' AND worker_id=?",
                ("failed" if error else "succeeded", result, error, time.time(), task_id, worker_id),
            )

    def next_deadline(self) -> Optional[float]:
        """返回最近到期时间（供事件驱动调度器精确休眠，避免忙等空转）。"""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MIN(ts) AS earliest FROM ("
                "  SELECT MIN(deadline_at) AS ts FROM tasks WHERE status IN ('queued','running') "
                "  UNION ALL "
                "  SELECT MIN(lease_until) AS ts FROM tasks WHERE status='running' AND lease_until IS NOT NULL"
                ")"
            ).fetchone()
        if row is None or row["earliest"] is None:
            return None
        return float(row["earliest"])
