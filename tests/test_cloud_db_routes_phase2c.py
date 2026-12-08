# -*- coding: utf-8 -*-
"""
Phase 2C & Phase 3A/3B 云端数据库策略、调度器控制、对账、冲突处置与腾讯对账薄路由单测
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


def _install_mock_submod(
    monkeypatch: pytest.MonkeyPatch,
    sub_name: str,
    attrs: dict[str, Any],
) -> Any:
    pkg_name = "src.backend.services.cloud_db"
    pkg_mod = importlib.import_module(pkg_name)
    sub_mod = _ensure_submod(monkeypatch, pkg_mod, pkg_name, sub_name)
    for k, v in attrs.items():
        monkeypatch.setattr(sub_mod, k, v, raising=False)
    return sub_mod


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(settings_router)
    return TestClient(app)


def test_sync_policy_get_and_update_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import settings as settings_route_mod

    broadcast_calls: list[tuple[str, dict[str, Any]]] = []

    async def _fake_broadcast(event: str, data: dict[str, Any]) -> None:
        broadcast_calls.append((event, data))

    monkeypatch.setattr(settings_route_mod.broadcaster, "broadcast", _fake_broadcast)

    saved: dict[str, Any] = {}

    class _FakeScheduler:
        def get_runtime_status(self) -> dict[str, Any]:
            return {"running": True, "paused": False}

    _install_mock_submod(
        monkeypatch,
        "outbox_store",
        {
            "get_reconcile_status": lambda: {
                "success": True,
                "ok": True,
                "read_only_mode": saved.get("read_only_mode", False),
                "operator_name": saved.get("operator_name", "alice"),
                "policy": {"auto_sync_enabled": saved.get("auto_sync", False)},
                "last_reconcile_summaries": {"bacterial": None, "viral": None},
            },
            "set_operator_name": lambda name: saved.update({"operator_name": name}) or {"ok": True},
            "set_read_only_mode": lambda flag: saved.update({"read_only_mode": flag}) or {"ok": True},
            "set_auto_sync_policy": lambda pol: saved.update({"auto_sync": bool(pol.get("auto_sync_enabled"))}) or {"ok": True},
        },
    )
    _install_mock_submod(
        monkeypatch,
        "sync_scheduler",
        {"get_cloud_db_sync_scheduler": lambda: _FakeScheduler()},
    )
    client = _make_client()

    r_get = client.get("/api/settings/cloud_databases/sync/policy")
    assert r_get.status_code == 200
    assert r_get.json()["scheduler"]["running"] is True

    r_post = client.post(
        "/api/settings/cloud_databases/sync/policy",
        json={
            "operator_name": "bob",
            "read_only_mode": True,
            "policy": {"auto_sync_enabled": True, "target_mode": "production"},
        },
    )
    assert r_post.status_code == 200
    body = r_post.json()
    assert body["ok"] is True
    assert saved["operator_name"] == "bob"
    assert saved["read_only_mode"] is True
    assert saved["auto_sync"] is True
    assert broadcast_calls == [("data_updated", {"module": "cloud_db_sync"})]


def test_scheduler_control_reconcile_conflict_and_merge_routes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []

    class _FakeScheduler:
        def pause(self) -> None:
            calls.append("pause")

        def resume(self) -> None:
            calls.append("resume")

        def trigger_now(self, *, direction: str = "both", profiles: tuple[str, ...] = ("bacterial", "viral")) -> dict[str, Any]:
            calls.append(("trigger_now", direction, profiles))
            return {"success": True, "ok": True, "total_pushed": 2, "total_pulled": 5}

        def get_runtime_status(self) -> dict[str, Any]:
            return {"running": True, "paused": False}

    _install_mock_submod(
        monkeypatch,
        "sync_scheduler",
        {"get_cloud_db_sync_scheduler": lambda: _FakeScheduler()},
    )
    _install_mock_submod(
        monkeypatch,
        "reconciler",
        {
            "run_hash_reconciliation": lambda pid, *, target_mode="shadow", auto_heal=True: {
                "success": True,
                "ok": True,
                "profile_id": pid,
                "target_mode": target_mode,
                "auto_heal": auto_heal,
                "healed_count": 3,
            }
        },
    )
    _install_mock_submod(
        monkeypatch,
        "conflict_resolver",
        {
            "resolve_conflict": lambda cid, *, resolution, resolution_note="", target_mode="production": {
                "success": True,
                "ok": True,
                "conflict_id": cid,
                "resolution": resolution,
                "resolution_note": resolution_note,
                "target_mode": target_mode,
            },
            "preflight_production_merge": lambda pid: {
                "success": True,
                "ok": True,
                "profile_id": pid,
                "recommended_action": "push_first_then_pull",
            },
        },
    )

    client = _make_client()

    r_sched = client.get("/api/settings/cloud_databases/sync/scheduler/status")
    assert r_sched.status_code == 200
    assert r_sched.json()["running"] is True

    assert client.post("/api/settings/cloud_databases/sync/scheduler/control", json={"action": "pause"}).json()["ok"] is True
    assert client.post("/api/settings/cloud_databases/sync/scheduler/control", json={"action": "resume"}).json()["ok"] is True
    r_trig = client.post(
        "/api/settings/cloud_databases/sync/scheduler/control",
        json={"action": "trigger_now", "direction": "push", "profiles": ["bacterial"]},
    )
    assert r_trig.status_code == 200
    assert r_trig.json()["total_pushed"] == 2
    assert calls[0] == "pause"
    assert calls[1] == "resume"

    r_rec = client.post(
        "/api/settings/cloud_databases/bacterial/reconcile",
        json={"target_mode": "shadow", "auto_heal": True},
    )
    assert r_rec.status_code == 200
    assert r_rec.json()["healed_count"] == 3

    r_cnf = client.post(
        "/api/settings/cloud_databases/conflicts/cnf_123/resolve",
        json={"resolution": "adopt_cloud", "resolution_note": "人工确认"},
    )
    assert r_cnf.status_code == 200
    assert r_cnf.json()["conflict_id"] == "cnf_123"

    r_pre = client.get("/api/settings/cloud_databases/viral/preflight_merge")
    assert r_pre.status_code == 200
    assert r_pre.json()["recommended_action"] == "push_first_then_pull"


def test_allocation_and_tencent_reconcile_routes_and_error_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_mock_submod(
        monkeypatch,
        "allocation_guard",
        {
            "probe_cloud_occupied_codes_and_slots": lambda pid, genus, *, box_ids=(): {
                "success": True,
                "ok": True,
                "online": True,
                "profile_id": pid,
                "genus_code": genus,
                "occupied_slots_by_box": {b: [1, 2, 3] for b in box_ids},
            },
            "promote_temp_sample_codes": lambda pid, mappings: {
                "success": True,
                "ok": True,
                "profile_id": pid,
                "promoted_count": len(mappings),
            },
        },
    )
    _install_mock_submod(
        monkeypatch,
        "tencent_reconciler",
        {
            "reconcile_sheet_rows_with_db": lambda rows, dbs, *, header_aliases=None, compare_fields=(): {
                "success": True,
                "ok": True,
                "summary": {"matched_count": len(rows)},
            },
            "validate_writeback_plan": lambda writes, rows, *, header_aliases=None: {
                "success": True,
                "ok": True,
                "safe_to_write": True,
            },
            "aggregate_phage_host_matrix": lambda assays: {
                "success": True,
                "ok": True,
                "stats": {"total_assays": len(assays)},
            },
        },
    )
    client = _make_client()

    r_probe = client.post(
        "/api/settings/cloud_databases/bacterial/allocation/probe",
        json={"genus_code": "QDBA", "box_ids": ["QDBA-AE"]},
    )
    assert r_probe.status_code == 200
    assert r_probe.json()["occupied_slots_by_box"]["QDBA-AE"] == [1, 2, 3]

    r_prom = client.post(
        "/api/settings/cloud_databases/bacterial/allocation/promote",
        json={"mappings": [{"sample_id": "rec-1", "new_sample_code": "QDBA0500"}]},
    )
    assert r_prom.status_code == 200
    assert r_prom.json()["promoted_count"] == 1

    r_tx_rec = client.post(
        "/api/settings/cloud_databases/tencent/reconcile",
        json={"sheet_rows": [{"sample_code": "QDBA0001"}], "db_samples": []},
    )
    assert r_tx_rec.json()["summary"]["matched_count"] == 1

    r_tx_wb = client.post(
        "/api/settings/cloud_databases/tencent/validate_writeback",
        json={"planned_writes": [], "current_sheet_rows": []},
    )
    assert r_tx_wb.json()["safe_to_write"] is True

    r_tx_mat = client.post(
        "/api/settings/cloud_databases/tencent/matrix",
        json={"assays": [{"phage_code": "QDPA0001", "host_strain_code": "QDBA0001", "lysis_score": 4}]},
    )
    assert r_tx_mat.json()["stats"]["total_assays"] == 1

    # 异常兜底验证
    def _boom(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("reconcile_boom")

    _install_mock_submod(monkeypatch, "reconciler", {"run_hash_reconciliation": _boom})
    r_err = client.post("/api/settings/cloud_databases/bacterial/reconcile", json={})
    assert r_err.status_code == 200
    assert r_err.json() == {"success": False, "ok": False, "error": "reconcile_boom"}
