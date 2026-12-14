# -*- coding: utf-8 -*-
"""
Phase 2B 云端数据库拉取状态查询与云->本地只读拉取路由单测
"""
from __future__ import annotations

import importlib
import sys
import types
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.backend.routes.settings import router as settings_router

pytestmark = pytest.mark.offline


def _ensure_submod(
    monkeypatch: pytest.MonkeyPatch,
    pkg_mod: Any,
    pkg_name: str,
    sub_name: str,
) -> Any:
    full_name = f"{pkg_name}.{sub_name}"
    try:
        sub_mod = importlib.import_module(full_name)
    except ImportError:
        sub_mod = types.ModuleType(full_name)
        monkeypatch.setitem(sys.modules, full_name, sub_mod)
    monkeypatch.setattr(pkg_mod, sub_name, sub_mod, raising=False)
    return sub_mod


def _install_mock_pull_services(
    monkeypatch: pytest.MonkeyPatch,
    *,
    outbox_attrs: dict[str, Any] | None = None,
    pull_attrs: dict[str, Any] | None = None,
    applier_attrs: dict[str, Any] | None = None,
) -> None:
    pkg_name = "src.backend.services.cloud_db"
    pkg_mod = importlib.import_module(pkg_name)
    outbox_mod = _ensure_submod(monkeypatch, pkg_mod, pkg_name, "outbox_store")
    pull_mod = _ensure_submod(monkeypatch, pkg_mod, pkg_name, "pull_engine")
    applier_mod = _ensure_submod(monkeypatch, pkg_mod, pkg_name, "local_applier")

    for k, v in (outbox_attrs or {}).items():
        monkeypatch.setattr(outbox_mod, k, v, raising=False)
    for k, v in (pull_attrs or {}).items():
        monkeypatch.setattr(pull_mod, k, v, raising=False)
    for k, v in (applier_attrs or {}).items():
        monkeypatch.setattr(applier_mod, k, v, raising=False)


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(settings_router)
    return TestClient(app)


def test_get_cloud_db_pull_status_route_success_and_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_pull_status() -> dict[str, Any]:
        return {
            "success": True,
            "ok": True,
            "device_id": "dev-01",
            "cursors": [
                {
                    "db_target": "bacterial",
                    "table_name": "bacterial_samples",
                    "last_cursor_ts": "2026-12-08 01:00:00.000",
                    "last_pulled_rows": 484,
                }
            ],
            "last_pull_summaries": {"bacterial": {"pulled_count": 1973}, "viral": None},
        }

    _install_mock_pull_services(monkeypatch, outbox_attrs={"get_pull_status": _fake_pull_status})
    client = _make_client()

    resp = client.get("/api/settings/cloud_databases/pull/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["device_id"] == "dev-01"
    assert len(body["cursors"]) == 1

    def _fail_status() -> dict[str, Any]:
        raise RuntimeError("pull_status_boom")

    _install_mock_pull_services(monkeypatch, outbox_attrs={"get_pull_status": _fail_status})
    resp_err = client.get("/api/settings/cloud_databases/pull/status")
    assert resp_err.status_code == 200
    assert resp_err.json() == {"success": False, "ok": False, "error": "pull_status_boom"}


def test_pull_cloud_db_route_shadow_compare_progress_and_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.routes import settings as settings_route_mod

    broadcast_calls: list[tuple[str, dict[str, Any]]] = []
    broadcast_sync_calls: list[tuple[str, dict[str, Any]]] = []

    async def _fake_broadcast(event: str, data: dict[str, Any]) -> None:
        broadcast_calls.append((event, data))

    monkeypatch.setattr(settings_route_mod.broadcaster, "broadcast", _fake_broadcast)
    monkeypatch.setattr(
        settings_route_mod.broadcaster,
        "broadcast_sync",
        lambda event, data: broadcast_sync_calls.append((event, data)),
    )

    pull_calls: list[dict[str, Any]] = []
    compare_calls: list[str] = []

    def _fake_pull(
        profile_id: str,
        *,
        target_mode: str = "shadow",
        page_size: int = 200,
        reset_cursors: bool = False,
        progress_callback: Any = None,
    ) -> dict[str, Any]:
        pull_calls.append(
            {
                "profile_id": profile_id,
                "target_mode": target_mode,
                "page_size": page_size,
                "reset_cursors": reset_cursors,
            }
        )
        if callable(progress_callback):
            progress_callback(
                {
                    "profile_id": profile_id,
                    "target_mode": target_mode,
                    "stage": "pulling",
                    "current_table": "bacterial_samples",
                    "pulled_count": 100,
                    "percent": 50,
                }
            )
        return {
            "success": True,
            "ok": True,
            "profile_id": profile_id,
            "target_mode": target_mode,
            "pulled_count": 1973,
            "deleted_count": 0,
            "reconnect_count": 0,
            "table_breakdown": {},
        }

    def _fake_compare(profile_id: str) -> dict[str, Any]:
        compare_calls.append(profile_id)
        return {"matched": True, "profile_id": profile_id, "tables": {}}

    _install_mock_pull_services(
        monkeypatch,
        pull_attrs={"pull_cloud_to_local": _fake_pull},
        applier_attrs={"compare_shadow_with_local": _fake_compare},
    )
    client = _make_client()

    # 默认 shadow 模式 + compare_with_local=True 不应触发生产库 data_updated 广播
    resp_shadow = client.post(
        "/api/settings/cloud_databases/bacterial/pull",
        json={"compare_with_local": True},
    )
    assert resp_shadow.status_code == 200
    body_shadow = resp_shadow.json()
    assert body_shadow["ok"] is True
    assert body_shadow["target_mode"] == "shadow"
    assert body_shadow["shadow_comparison"]["matched"] is True
    assert pull_calls[-1] == {
        "profile_id": "bacterial",
        "target_mode": "shadow",
        "page_size": 200,
        "reset_cursors": False,
    }
    assert compare_calls == ["bacterial"]
    assert len(broadcast_sync_calls) == 1
    assert broadcast_sync_calls[0][0] == "cloud_db_pull_progress"
    assert broadcast_calls == []

    # production 模式成功应广播 data_updated
    resp_prod = client.post(
        "/api/settings/cloud_databases/viral/pull",
        json={"target_mode": "production", "page_size": 50, "reset_cursors": True},
    )
    assert resp_prod.status_code == 200
    assert resp_prod.json()["ok"] is True
    assert pull_calls[-1] == {
        "profile_id": "viral",
        "target_mode": "production",
        "page_size": 50,
        "reset_cursors": True,
    }
    assert broadcast_calls == [("data_updated", {"module": "cloud_db_sync"})]

    # 异常兜底
    def _raise_pull(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("pull_network_down")

    _install_mock_pull_services(monkeypatch, pull_attrs={"pull_cloud_to_local": _raise_pull})
    resp_err = client.post("/api/settings/cloud_databases/bacterial/pull", json={})
    assert resp_err.status_code == 200
    assert resp_err.json() == {"success": False, "ok": False, "error": "pull_network_down"}


def test_pull_route_hash_chunked_dispatches_to_hash_diff_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """compare_mode=hash_chunked 时直接走分层哈希分块对比，不触发全量影子拉取。"""
    from src.backend.services.cloud_db import hash_diff_engine

    called: list[str] = []

    def _fake_hash_compare(profile_id: str, **kwargs: Any) -> dict[str, Any]:
        cb = kwargs.get("progress_callback")
        if callable(cb):
            cb({"profile_id": profile_id, "stage": "done", "percent": 100})
        called.append(profile_id)
        return {
            "success": True,
            "ok": True,
            "profile_id": profile_id,
            "target_mode": "shadow",
            "compare_mode": "hash_chunked",
            "pulled_count": 0,
            "deleted_count": 0,
            "hash_stats": {"skipped_rows": 3995, "diff_buckets": 0, "buckets_scanned": 0},
            "shadow_comparison": {"matched": True, "compare_mode": "hash_chunked", "tables": {}},
        }

    monkeypatch.setattr(hash_diff_engine, "compare_cloud_with_local_by_hash", _fake_hash_compare)
    client = _make_client()
    resp = client.post(
        "/api/settings/cloud_databases/viral/pull",
        json={"target_mode": "shadow", "compare_with_local": True, "compare_mode": "hash_chunked"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["compare_mode"] == "hash_chunked"
    assert body["pulled_count"] == 0
    assert body["hash_stats"]["skipped_rows"] == 3995
    assert called == ["viral"]

