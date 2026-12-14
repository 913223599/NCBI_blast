# -*- coding: utf-8 -*-
"""
TiDB Cloud 三槽位（bacterial / viral / auth）轻量连接池与 TLS 上下文缓存。

职责边界：
- 按 (ssl_mode, ca_path) 进程内缓存 ssl.SSLContext，避免每次建连重读磁盘根证书束；
- 按 (profile_id, host, port, username, database, ssl_mode, ca_path, autocommit) 严格分槽隔离复用空闲连接；
- 建连握手直接携带 database 参数，消除额外的 USE 往返 RTT；
- 仅用于真实 PyMySQL 连接；自定义 connection_factory 仍由调用方独立托管。
"""

from __future__ import annotations

import hashlib
import logging
import re
import ssl
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_SAFE_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")

PoolKey = Tuple[str, str, int, str, str, str, str, str, bool]

_SSL_CACHE_LOCK = threading.Lock()
_SSL_CONTEXT_CACHE: Dict[Tuple[str, str], ssl.SSLContext] = {}


def resolve_ca_file(custom_ca_path: str) -> Optional[str]:
    cleaned = str(custom_ca_path or "").strip()
    if cleaned:
        return cleaned
    try:
        import certifi

        return str(certifi.where())
    except Exception as exc:
        logger.debug("加载 certifi CA 证书路径失败，回退系统证书库: %s", exc)
        return None


def get_cached_ssl_context(ssl_mode: str, custom_ca_path: str) -> Optional[ssl.SSLContext]:
    """返回缓存的 TLS SSLContext（disabled 返回 None），避免重复解析 CA 根证书文件。"""
    mode = str(ssl_mode or "verify_identity").strip()
    if mode == "disabled":
        return None
    ca_file = resolve_ca_file(custom_ca_path) or ""
    cache_key = (mode, ca_file)
    with _SSL_CACHE_LOCK:
        cached = _SSL_CONTEXT_CACHE.get(cache_key)
        if cached is not None:
            return cached
        ctx = ssl.create_default_context(cafile=(ca_file or None))
        if mode == "verify_identity":
            ctx.check_hostname = True
            ctx.verify_mode = ssl.CERT_REQUIRED
        elif mode == "verify_ca":
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_REQUIRED
        else:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        _SSL_CONTEXT_CACHE[cache_key] = ctx
        return ctx


def clear_ssl_context_cache() -> None:
    with _SSL_CACHE_LOCK:
        _SSL_CONTEXT_CACHE.clear()


def _safe_close(conn: Any) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except Exception as exc:
        logger.debug("关闭云端数据库连接池连接异常: %s", exc)


class CloudDbConnectionPool:
    """线程安全、严格分槽隔离的短 TTL 空闲连接池。"""

    def __init__(
        self,
        *,
        idle_ttl_sec: float = 90.0,
        max_idle_per_slot: int = 2,
    ) -> None:
        self._idle_ttl_sec = max(0.01, float(idle_ttl_sec))
        self._max_idle_per_slot = max(1, int(max_idle_per_slot))
        self._lock = threading.Lock()
        self._idle: Dict[PoolKey, List[Tuple[Any, float]]] = {}

    def _build_key(
        self,
        profile_id: str,
        effective: Dict[str, Any],
        password: str,
        *,
        autocommit: bool,
        select_database: bool,
    ) -> PoolKey:
        db_name = str(effective.get("database") or "").strip() if select_database else ""
        pwd_tag = hashlib.sha256(str(password or "").encode("utf-8")).hexdigest()[:16]
        return (
            str(profile_id or "").strip().lower(),
            str(effective.get("host") or "").strip(),
            int(effective.get("port") or 4000),
            str(effective.get("username") or "").strip(),
            pwd_tag,
            db_name,
            str(effective.get("ssl_mode") or "verify_identity").strip(),
            str(effective.get("ssl_ca_path") or "").strip(),
            bool(autocommit),
        )

    def acquire(
        self,
        profile_id: str,
        effective: Dict[str, Any],
        password: str,
        pymysql_mod: Any,
        *,
        autocommit: bool = False,
        select_database: bool = True,
        min_rw_timeout_sec: int = 60,
    ) -> Tuple[PoolKey, Any, bool]:
        key = self._build_key(
            profile_id,
            effective,
            password,
            autocommit=autocommit,
            select_database=select_database,
        )
        now = time.monotonic()
        stale_conns: List[Any] = []
        reused_conn: Any = None

        with self._lock:
            bucket = self._idle.get(key)
            if bucket:
                while bucket:
                    cand, stored_at = bucket.pop()
                    is_open = bool(getattr(cand, "open", True))
                    if is_open and (now - stored_at) <= self._idle_ttl_sec:
                        reused_conn = cand
                        break
                    stale_conns.append(cand)
                if not bucket:
                    self._idle.pop(key, None)

        for stale in stale_conns:
            _safe_close(stale)

        if reused_conn is not None:
            return key, reused_conn, True

        connect_kwargs: Dict[str, Any] = {
            "host": effective["host"],
            "port": int(effective["port"]),
            "user": effective["username"],
            "password": password,
            "connect_timeout": int(effective["connect_timeout_sec"]),
            "read_timeout": max(int(effective["read_timeout_sec"]), min_rw_timeout_sec),
            "write_timeout": max(int(effective["write_timeout_sec"]), min_rw_timeout_sec),
            "charset": "utf8mb4",
            "autocommit": bool(autocommit),
            "init_command": "SET time_zone = '+00:00'",
        }
        if select_database:
            db_name = str(effective.get("database") or "").strip()
            if not db_name or not _SAFE_DB_NAME_RE.fullmatch(db_name):
                raise ValueError(f"非法的数据库标识符: {db_name!r}")
            connect_kwargs["database"] = db_name

        ssl_ctx = get_cached_ssl_context(
            str(effective.get("ssl_mode", "verify_identity")),
            str(effective.get("ssl_ca_path", "")),
        )
        if ssl_ctx is not None:
            connect_kwargs["ssl"] = ssl_ctx

        conn = pymysql_mod.connect(**connect_kwargs)
        return key, conn, False

    def release(self, key: Optional[PoolKey], conn: Any, *, broken: bool = False) -> None:
        if conn is None:
            return
        if broken or key is None or not bool(getattr(conn, "open", True)):
            _safe_close(conn)
            return

        to_close: Any = None
        now = time.monotonic()
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            if len(bucket) >= self._max_idle_per_slot:
                to_close = conn
            else:
                bucket.append((conn, now))
        if to_close is not None:
            _safe_close(to_close)

    def close_all(self) -> None:
        conns: List[Any] = []
        with self._lock:
            for bucket in self._idle.values():
                for conn, _ts in bucket:
                    conns.append(conn)
            self._idle.clear()
        for conn in conns:
            _safe_close(conn)


_GLOBAL_POOL = CloudDbConnectionPool(idle_ttl_sec=90.0, max_idle_per_slot=2)


def get_cloud_db_connection_pool() -> CloudDbConnectionPool:
    return _GLOBAL_POOL


def close_all_pooled_connections() -> None:
    _GLOBAL_POOL.close_all()
