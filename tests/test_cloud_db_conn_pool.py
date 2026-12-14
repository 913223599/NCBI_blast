# -*- coding: utf-8 -*-
"""TiDB Cloud 连接池、TLS 上下文缓存与直传 database 握手优化离线单元测试。"""

from __future__ import annotations

import time
from typing import Any, Dict, List

import pytest

from src.backend.services.cloud_db import conn_pool

pytestmark = pytest.mark.offline


class _FakeConn:
    def __init__(self, kwargs: Dict[str, Any]) -> None:
        self.kwargs = dict(kwargs)
        self.open = True
        self.closed = False
        self.rollback_calls = 0

    def rollback(self) -> None:
        self.rollback_calls += 1

    def close(self) -> None:
        self.open = False
        self.closed = True


class _FakePyMySQL:
    def __init__(self) -> None:
        self.connect_calls: List[Dict[str, Any]] = []

    def connect(self, **kwargs: Any) -> _FakeConn:
        self.connect_calls.append(dict(kwargs))
        return _FakeConn(kwargs)


def _sample_effective(database: str = "biobank_bacterial") -> Dict[str, Any]:
    return {
        "host": "gateway.example.invalid",
        "port": 4000,
        "username": "test_user",
        "database": database,
        "connect_timeout_sec": 8,
        "read_timeout_sec": 30,
        "write_timeout_sec": 30,
        "ssl_mode": "disabled",
        "ssl_ca_path": "",
    }


def test_pool_reuses_connection_within_same_slot_and_passes_database_directly() -> None:
    pool = conn_pool.CloudDbConnectionPool(idle_ttl_sec=60.0, max_idle_per_slot=2)
    fake_mod = _FakePyMySQL()

    key1, c1, reused1 = pool.acquire(
        "bacterial", _sample_effective("biobank_bacterial"), "secret", fake_mod, autocommit=False
    )
    assert reused1 is False
    assert len(fake_mod.connect_calls) == 1
    assert fake_mod.connect_calls[0]["database"] == "biobank_bacterial"

    pool.release(key1, c1, broken=False)

    key2, c2, reused2 = pool.acquire(
        "bacterial", _sample_effective("biobank_bacterial"), "secret", fake_mod, autocommit=False
    )
    assert reused2 is True
    assert c2 is c1
    assert len(fake_mod.connect_calls) == 1

    # 不同槽位严格隔离，绝不混用连接
    key3, c3, reused3 = pool.acquire(
        "viral", _sample_effective("biobank_viral"), "secret", fake_mod, autocommit=False
    )
    assert reused3 is False
    assert c3 is not c1
    assert fake_mod.connect_calls[1]["database"] == "biobank_viral"

    pool.release(key2, c2, broken=True)
    assert c2.closed is True
    pool.release(key3, c3, broken=False)
    pool.close_all()
    assert c3.closed is True


def test_pool_evicts_expired_idle_connection() -> None:
    pool = conn_pool.CloudDbConnectionPool(idle_ttl_sec=0.05, max_idle_per_slot=2)
    fake_mod = _FakePyMySQL()

    key, c1, _ = pool.acquire(
        "bacterial", _sample_effective("biobank_bacterial"), "secret", fake_mod, autocommit=False
    )
    pool.release(key, c1, broken=False)
    time.sleep(0.08)

    _, c2, reused = pool.acquire(
        "bacterial", _sample_effective("biobank_bacterial"), "secret", fake_mod, autocommit=False
    )
    assert reused is False
    assert c1.closed is True
    assert c2 is not c1
    pool.close_all()


def test_ssl_context_cache_returns_same_instance() -> None:
    conn_pool.clear_ssl_context_cache()
    ctx1 = conn_pool.get_cached_ssl_context("verify_identity", "")
    ctx2 = conn_pool.get_cached_ssl_context("verify_identity", "")
    assert ctx1 is not None
    assert ctx1 is ctx2
    assert conn_pool.get_cached_ssl_context("disabled", "") is None
