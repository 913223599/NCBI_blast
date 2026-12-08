# -*- coding: utf-8 -*-
"""
Phase 2A 云端数据库同步总开关、Outbox 状态查询与本地->云单向推送路由单测
"""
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


def _install_mock_cloud_db_sync_services(
    monkeypatch: pytest.MonkeyPatch,
    *,
    outbox_attrs: dict[str, Any] | None = None,
    push_attrs: dict[str, Any] | None = None,
) -> tuple[Any, Any]:
    """确保无论 outbox_store / push_engine 是否已在磁盘就绪，都能安全注入或替换函数。"""
    pkg_name = "src.backend.services.cloud_db"
    try:
        pkg_mod = importlib.import_module(pkg_name)
    except ImportError:
        pkg_mod = types.ModuleType(pkg_name)
        pkg_mod.__path__ = []  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, pkg_name, pkg_mod)

    outbox_mod = _ensure_submod(monkeypatch, pkg_mod, pkg_name, "outbox_store")
    push_mod = _ensure_submod(monkeypatch, pkg_mod, pkg_name, "push_engine")

    for key, val in (outbox_attrs or {}).items():
        monkeypatch.setattr(outbox_mod, key, val, raising=False)
    for key, val in (push_attrs or {}).items():
        monkeypatch.setattr(push_mod, key, val, raising=False)

    return outbox_mod, push_mod


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(settings_router)
    return TestClient(app)


def test_get_cloud_db_sync_status_route_success_and_error(monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []

    def _fake_get_status() -> dict[str, Any]:
        calls.append("called")
        return {
            "success": True,
            "ok": True,
            "sync_enabled": False,
            "device_id": "dev-local-001",
            "outbox_counts": {
                "pending": 12,
                "pushed": 45,
                "conflict": 1,
                "failed": 0,
                "total": 58,
            },
            "open_conflict_count": 1,
            "conflicts": [
                {
                    "conflict_id": "cnf_001",
                    "db_target": "bacterial",
                    "table_name": "strains",
                    "entity_id": "ST-0001",
                    "conflict_type": "version_mismatch",
                    "message": "远端 sync_version 高于本地基线",
                    "local_sync_version": 1,
                    "remote_sync_version": 3,
                    "status": "open",
                    "created_at": "2026-12-07 23:00:00",
                }
            ],
        }

    _install_mock_cloud_db_sync_services(
        monkeypatch,
        outbox_attrs={"get_sync_status": _fake_get_status},
    )
    client = _make_client()

    resp = client.get("/api/settings/cloud_databases/sync/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["ok"] is True
    assert body["sync_enabled"] is False
    assert body["device_id"] == "dev-local-001"
    assert body["outbox_counts"]["pending"] == 12
    assert body["open_conflict_count"] == 1
    assert len(body["conflicts"]) == 1
    assert calls == ["called"]

    def _failing_status() -> dict[str, Any]:
        raise RuntimeError("sqlite_locked")

    _install_mock_cloud_db_sync_services(
        monkeypatch,
        outbox_attrs={"get_sync_status": _failing_status},
    )
    resp_err = client.get("/api/settings/cloud_databases/sync/status")
    assert resp_err.status_code == 200
    assert resp_err.json() == {"success": False, "ok": False, "error": "sqlite_locked"}


def test_toggle_cloud_db_sync_route_broadcast_and_error(monkeypatch: pytest.MonkeyPatch):
    from src.backend.routes import settings as settings_route_mod

    broadcast_calls: list[tuple[str, dict[str, Any]]] = []

    async def _fake_broadcast(event: str, data: dict[str, Any]) -> None:
        broadcast_calls.append((event, data))

    monkeypatch.setattr(settings_route_mod.broadcaster, "broadcast", _fake_broadcast)

    toggle_calls: list[bool] = []

    def _fake_set_enabled(enabled: bool) -> dict[str, Any]:
        toggle_calls.append(enabled)
        return {
            "success": True,
            "ok": True,
            "sync_enabled": enabled,
            "device_id": "dev-local-001",
        }

    _install_mock_cloud_db_sync_services(
        monkeypatch,
        outbox_attrs={"set_sync_enabled": _fake_set_enabled},
    )
    client = _make_client()

    resp_on = client.post("/api/settings/cloud_databases/sync/toggle", json={"enabled": True})
    assert resp_on.status_code == 200
    assert resp_on.json()["sync_enabled"] is True
    assert toggle_calls == [True]
    assert broadcast_calls == [("data_updated", {"module": "cloud_db_sync"})]

    # 返回失败时不触发广播
    broadcast_calls.clear()

    def _failed_set_enabled(enabled: bool) -> dict[str, Any]:
        return {
            "success": False,
            "ok": False,
            "sync_enabled": enabled,
            "error": "db_readonly",
        }

    _install_mock_cloud_db_sync_services(
        monkeypatch,
        outbox_attrs={"set_sync_enabled": _failed_set_enabled},
    )
    resp_fail = client.post("/api/settings/cloud_databases/sync/toggle", json={"enabled": False})
    assert resp_fail.status_code == 200
    assert resp_fail.json()["ok"] is False
    assert broadcast_calls == []

    # 抛出异常时兜底且不广播
    def _raising_set_enabled(enabled: bool) -> dict[str, Any]:
        raise ValueError(f"toggle_boom:{enabled}")

    _install_mock_cloud_db_sync_services(
        monkeypatch,
        outbox_attrs={"set_sync_enabled": _raising_set_enabled},
    )
    resp_exc = client.post("/api/settings/cloud_databases/sync/toggle", json={"enabled": True})
    assert resp_exc.status_code == 200
    assert resp_exc.json() == {"success": False, "ok": False, "error": "toggle_boom:True"}
    assert broadcast_calls == []


def test_push_cloud_db_outbox_route_dry_run_real_push_and_error(monkeypatch: pytest.MonkeyPatch):
    from src.backend.routes import settings as settings_route_mod

    broadcast_calls: list[tuple[str, dict[str, Any]]] = []

    async def _fake_broadcast(event: str, data: dict[str, Any]) -> None:
        broadcast_calls.append((event, data))

    monkeypatch.setattr(settings_route_mod.broadcaster, "broadcast", _fake_broadcast)

    push_calls: list[tuple[str, bool, bool, int]] = []
    broadcast_sync_calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        settings_route_mod.broadcaster,
        "broadcast_sync",
        lambda event, data: broadcast_sync_calls.append((event, data)),
    )

    def _fake_push(
        profile_id: str,
        *,
        dry_run: bool = True,
        bootstrap_snapshot: bool = False,
        batch_size: int = 100,
        progress_callback: Any = None,
    ) -> dict[str, Any]:
        push_calls.append((profile_id, dry_run, bootstrap_snapshot, batch_size))
        if callable(progress_callback) and not dry_run:
            progress_callback(
                {
                    "profile_id": profile_id,
                    "dry_run": dry_run,
                    "stage": "pushing",
                    "current_table": "viral_samples",
                    "processed_rows": 4,
                    "total_rows": 8,
                    "percent": 50,
                }
            )
        return {
            "success": True,
            "ok": True,
            "profile_id": profile_id,
            "dry_run": dry_run,
            "planned_count": 10,
            "pushed_count": 0 if dry_run else 8,
            "idempotent_count": 0 if dry_run else 2,
            "conflict_count": 0,
            "degraded_sequences": 1,
            "blocked_count": 0,
            "reconnect_count": 0,
            "checked_at": "2026-12-07 23:05:00",
        }

    _install_mock_cloud_db_sync_services(
        monkeypatch,
        push_attrs={"push_outbox_to_cloud": _fake_push},
    )
    client = _make_client()

    # 1. 空 body 默认参数（dry_run=True, bootstrap_snapshot=False, batch_size=100），不触发广播
    resp_default = client.post("/api/settings/cloud_databases/bacterial/push")
    assert resp_default.status_code == 200
    body_default = resp_default.json()
    assert body_default["success"] is True
    assert body_default["dry_run"] is True
    assert body_default["planned_count"] == 10
    assert push_calls[-1] == ("bacterial", True, False, 100)
    assert broadcast_calls == []

    # 2. 正式推送（dry_run=False）且成功时触发 cloud_db_sync 广播
    resp_push = client.post(
        "/api/settings/cloud_databases/viral/push",
        json={"dry_run": False, "bootstrap_snapshot": True, "batch_size": 50},
    )
    assert resp_push.status_code == 200
    body_push = resp_push.json()
    assert body_push["success"] is True
    assert body_push["ok"] is True
    assert body_push["dry_run"] is False
    assert body_push["pushed_count"] == 8
    assert push_calls[-1] == ("viral", False, True, 50)
    assert broadcast_calls == [("data_updated", {"module": "cloud_db_sync"})]
    assert broadcast_sync_calls == [
        (
            "cloud_db_push_progress",
            {
                "profile_id": "viral",
                "dry_run": False,
                "stage": "pushing",
                "current_table": "viral_samples",
                "processed_rows": 4,
                "total_rows": 8,
                "percent": 50,
            },
        )
    ]

    # 3. 正式推送失败时不广播
    broadcast_calls.clear()

    def _failed_push(
        profile_id: str,
        *,
        dry_run: bool = True,
        bootstrap_snapshot: bool = False,
        batch_size: int = 100,
        progress_callback: Any = None,
    ) -> dict[str, Any]:
        return {
            "success": False,
            "ok": False,
            "profile_id": profile_id,
            "dry_run": dry_run,
            "error_code": "sync_disabled",
            "error": "全局同步开关已关闭",
        }

    _install_mock_cloud_db_sync_services(
        monkeypatch,
        push_attrs={"push_outbox_to_cloud": _failed_push},
    )
    resp_fail = client.post(
        "/api/settings/cloud_databases/bacterial/push",
        json={"dry_run": False, "bootstrap_snapshot": True, "batch_size": 100},
    )
    assert resp_fail.status_code == 200
    assert resp_fail.json()["error_code"] == "sync_disabled"
    assert broadcast_calls == []

    # 4. 抛出异常时兜底且不广播
    def _raising_push(
        profile_id: str,
        *,
        dry_run: bool = True,
        bootstrap_snapshot: bool = False,
        batch_size: int = 100,
        progress_callback: Any = None,
    ) -> dict[str, Any]:
        raise RuntimeError(f"push_crash:{profile_id}")

    _install_mock_cloud_db_sync_services(
        monkeypatch,
        push_attrs={"push_outbox_to_cloud": _raising_push},
    )
    resp_exc = client.post(
        "/api/settings/cloud_databases/bacterial/push",
        json={"dry_run": False},
    )
    assert resp_exc.status_code == 200
    assert resp_exc.json() == {"success": False, "ok": False, "error": "push_crash:bacterial"}
    assert broadcast_calls == []
