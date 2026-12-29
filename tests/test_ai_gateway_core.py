# -*- coding: utf-8 -*-
"""统一 AI 网关核心引擎离线单测：存储、租约、幂等、恢复、HTTP 守卫与事件调度。"""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.offline


def test_store_lifecycle_idempotency_and_recover(tmp_path: Path) -> None:
    from src.core.ai_gateway.schemas import TaskCreate
    from src.core.ai_gateway.store import GatewayStore, InstanceLock

    db_path = tmp_path / "gateway.sqlite3"
    lock1 = InstanceLock(db_path)
    lock1.acquire()
    try:
        lock2 = InstanceLock(db_path)
        with pytest.raises(RuntimeError, match="已被另一个"):
            lock2.acquire()
    finally:
        lock1.release()

    store = GatewayStore(db_path)
    spec = TaskCreate(provider="deepseek", prompt="hello world", idempotency_key="k1")
    t1 = store.create(spec)
    assert t1["provider"] == "web_deepseek"
    assert t1["status"] == "queued"

    # 幂等复用
    t1_again = store.create(spec)
    assert t1_again["id"] == t1["id"]

    # 同幂等键换载荷报 409
    with pytest.raises(ValueError, match="idempotency_key"):
        store.create(TaskCreate(provider="deepseek", prompt="different", idempotency_key="k1"))

    # 取消与重试
    cancelled = store.cancel(t1["id"])
    assert cancelled is not None and cancelled["status"] == "cancelled"
    retried = store.create(TaskCreate(provider="web_deepseek", prompt="hello world"), retry_of=t1["id"])
    assert retried["id"] != t1["id"]
    assert retried["retry_of"] == t1["id"]

    # 租约领取、重复领取幂等、心跳与恢复
    claim1 = store.claim("web_deepseek", "w1")
    assert claim1 is not None and claim1["id"] == retried["id"]
    claim_dup = store.claim("web_deepseek", "w1")
    assert claim_dup is not None and claim_dup["claim_token"] == claim1["claim_token"]
    assert store.finish_lease(claim1["id"], "w1", claim1["claim_token"], "heartbeat") is True

    # 模拟服务中断恢复（不自动重发，标记 execution_uncertain=True）
    store.recover()
    after = store.get(retried["id"])
    assert after is not None
    assert after["status"] == "failed"
    assert after["execution_uncertain"] is True


def test_lease_complete_idempotent_and_conflict(tmp_path: Path) -> None:
    from src.core.ai_gateway.schemas import TaskCreate
    from src.core.ai_gateway.store import GatewayStore

    store = GatewayStore(tmp_path / "lease.sqlite3")
    task = store.create(TaskCreate(provider="web_kimi", prompt="p"))
    claimed = store.claim("web_kimi", "worker-a")
    assert claimed is not None

    assert store.finish_lease(task["id"], "worker-a", claimed["claim_token"], "complete", "done text") is True
    # 相同租约与内容幂等确认
    assert store.finish_lease(task["id"], "worker-a", claimed["claim_token"], "complete", "done text") is True
    # 篡改内容或错误 token 应拒绝
    assert store.finish_lease(task["id"], "worker-a", claimed["claim_token"], "complete", "other") is False
    assert store.finish_lease(task["id"], "worker-a", "bad-token", "fail", "err") is False


def test_provider_registry_http_guard_and_mock_scheduler(tmp_path: Path) -> None:
    from src.core.ai_gateway.providers import ProviderRegistry
    from src.core.ai_gateway.scheduler import GatewayScheduler
    from src.core.ai_gateway.schemas import TaskCreate
    from src.core.ai_gateway.store import GatewayStore

    with pytest.raises(ValueError):
        ProviderRegistry(
            http_providers={"http_bad": {"base_url": "file:///etc/passwd", "api_key_env": None, "model": "m"}}
        )

    reg = ProviderRegistry(
        http_providers={"http_local": {"base_url": "https://api.example.com/v1", "api_key_env": None, "model": "test-m"}}
    )
    assert "mock" in reg.local_names
    assert "http_local" in reg.local_names

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "ok-from-http"}}]}

    class _FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *args, **kwargs):
            return _FakeResp()

    async def _run() -> None:
        with patch("httpx.AsyncClient", _FakeClient):
            out = await reg.execute({"provider": "http_local", "prompt": "hi", "model": None})
            assert out == "ok-from-http"

        store = GatewayStore(tmp_path / "sched.sqlite3")
        scheduler = GatewayScheduler(store, reg)
        await scheduler.start()
        try:
            task = store.create(TaskCreate(provider="mock", prompt="ping"))
            scheduler.notify()
            for _ in range(40):
                cur = store.get(task["id"])
                if cur and cur["status"] == "succeeded":
                    break
                await asyncio.sleep(0.05)
            final = store.get(task["id"])
            assert final is not None
            assert final["status"] == "succeeded"
            assert final["result"] == "模拟回复：ping"
        finally:
            await scheduler.stop()

    asyncio.run(_run())
