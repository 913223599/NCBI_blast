# -*- coding: utf-8 -*-
"""批次 6 P1 回归测试：本机回环守卫、LAN 500 脱敏、Outbox DDL 缓存与路由日志完整性。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

pytestmark = pytest.mark.offline


def test_local_desktop_service_blocks_non_loopback_lan_client() -> None:
    from src.backend.services.local_desktop_service import ensure_loopback_request

    lan_req = SimpleNamespace(client=SimpleNamespace(host="192.168.1.88"))
    with pytest.raises(HTTPException) as exc_info:
        ensure_loopback_request(lan_req)
    assert exc_info.value.status_code == 403

    for local_host in ("127.0.0.1", "::1", "localhost", "testclient"):
        ok_req = SimpleNamespace(client=SimpleNamespace(host=local_host))
        ensure_loopback_request(ok_req)


def test_unhandled_exception_middleware_sanitizes_error_for_lan_clients() -> None:
    from src.backend.api_server import UnhandledExceptionJsonMiddleware

    async def _boom_app(scope, receive, send):
        raise RuntimeError("SQLite error near /secret/internal/path/biobank.db")

    mw = UnhandledExceptionJsonMiddleware(_boom_app)
    sent: list[dict] = []

    async def _send(msg):
        sent.append(msg)

    async def _receive():
        return {"type": "http.request"}

    lan_scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/test",
        "client": ("10.0.0.42", 54321),
        "headers": [],
    }
    asyncio.run(mw(lan_scope, _receive, _send))

    body_bytes = b"".join(m.get("body", b"") for m in sent if m.get("type") == "http.response.body")
    payload = json.loads(body_bytes.decode("utf-8"))
    assert "/secret/internal/path" not in str(payload.get("detail", ""))
    assert payload.get("trace_id")


def test_outbox_ensure_schema_caches_initialized_db_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.services.cloud_db import outbox_store

    db_path = tmp_path / "outbox_cache.db"
    ddl_calls = 0
    orig_create = outbox_store._create_tables_on_conn

    def _counting_create(conn: sqlite3.Connection) -> None:
        nonlocal ddl_calls
        ddl_calls += 1
        orig_create(conn)

    monkeypatch.setattr(outbox_store, "_create_tables_on_conn", _counting_create)

    with closing(sqlite3.connect(db_path)) as conn:
        outbox_store.ensure_outbox_schema(conn)
        outbox_store.ensure_outbox_schema(conn)
        outbox_store.ensure_outbox_schema(conn)

    assert ddl_calls == 1, f"同一数据库文件重复 ensure_outbox_schema 应命中缓存只建表 1 次，实测 {ddl_calls} 次"
