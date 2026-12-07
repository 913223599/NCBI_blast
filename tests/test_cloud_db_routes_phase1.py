# -*- coding: utf-8 -*-
"""
Phase 1 云端数据库表结构检查、幂等迁移与双库一致性巡检路由单测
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


def _install_mock_cloud_db_services(
    monkeypatch: pytest.MonkeyPatch,
    *,
    migrator_attrs: dict[str, Any] | None = None,
    audit_attrs: dict[str, Any] | None = None,
) -> tuple[Any, Any]:
    """确保无论 cloud_db 服务包是否已在磁盘就绪，都能安全注入或替换迁移与巡检函数。"""
    pkg_name = "src.backend.services.cloud_db"
    migrator_name = f"{pkg_name}.migrator"
    audit_name = f"{pkg_name}.backup_and_audit"

    try:
        migrator_mod = importlib.import_module(migrator_name)
        audit_mod = importlib.import_module(audit_name)
    except ImportError:
        pkg_mod = types.ModuleType(pkg_name)
        pkg_mod.__path__ = []  # type: ignore[attr-defined]
        migrator_mod = types.ModuleType(migrator_name)
        audit_mod = types.ModuleType(audit_name)
        setattr(pkg_mod, "migrator", migrator_mod)
        setattr(pkg_mod, "backup_and_audit", audit_mod)
        monkeypatch.setitem(sys.modules, pkg_name, pkg_mod)
        monkeypatch.setitem(sys.modules, migrator_name, migrator_mod)
        monkeypatch.setitem(sys.modules, audit_name, audit_mod)

    for key, val in (migrator_attrs or {}).items():
        monkeypatch.setattr(migrator_mod, key, val, raising=False)
    for key, val in (audit_attrs or {}).items():
        monkeypatch.setattr(audit_mod, key, val, raising=False)

    return migrator_mod, audit_mod


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(settings_router)
    return TestClient(app)


def test_inspect_cloud_db_schema_route_success_and_error(monkeypatch: pytest.MonkeyPatch):
    captured: list[str] = []

    def _fake_inspect(profile_id: str) -> dict[str, Any]:
        captured.append(profile_id)
        return {
            "success": True,
            "ok": True,
            "profile_id": profile_id,
            "database": "biobank_bacterial",
            "engine_version": "8.0.11-TiDB-v8.5.3-serverless",
            "is_tidb": True,
            "schema_version": "20261207_v2_1",
            "schema_checksum": "sha256:abc123",
            "applied_versions": ["20261207_v2_1"],
            "expected_table_count": 12,
            "existing_table_count": 12,
            "missing_tables": [],
            "missing_columns": [],
            "missing_indexes": [],
            "checked_at": "2026-12-07 22:00:00",
            "error_code": "",
            "error": "",
        }

    _install_mock_cloud_db_services(
        monkeypatch,
        migrator_attrs={"inspect_schema": _fake_inspect},
    )
    client = _make_client()

    resp = client.get("/api/settings/cloud_databases/bacterial/schema")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["ok"] is True
    assert body["profile_id"] == "bacterial"
    assert body["expected_table_count"] == 12
    assert body["existing_table_count"] == 12
    assert body["schema_version"] == "20261207_v2_1"
    assert captured == ["bacterial"]

    def _failing_inspect(profile_id: str) -> dict[str, Any]:
        raise RuntimeError(f"boom:{profile_id}")

    _install_mock_cloud_db_services(
        monkeypatch,
        migrator_attrs={"inspect_schema": _failing_inspect},
    )
    resp_err = client.get("/api/settings/cloud_databases/viral/schema")
    assert resp_err.status_code == 200
    err_body = resp_err.json()
    assert err_body["success"] is False
    assert err_body["ok"] is False
    assert "boom:viral" in err_body["error"]


def test_migrate_cloud_db_schema_route_dry_run_and_apply_broadcast(monkeypatch: pytest.MonkeyPatch):
    from src.backend.routes import settings as settings_route_mod

    broadcast_calls: list[tuple[str, dict[str, Any]]] = []

    async def _fake_broadcast(event: str, data: dict[str, Any]) -> None:
        broadcast_calls.append((event, data))

    monkeypatch.setattr(settings_route_mod.broadcaster, "broadcast", _fake_broadcast)

    migrate_calls: list[tuple[str, bool, bool]] = []

    def _fake_apply(
        profile_id: str,
        *,
        dry_run: bool = False,
        run_explain_checks: bool = True,
    ) -> dict[str, Any]:
        migrate_calls.append((profile_id, dry_run, run_explain_checks))
        if dry_run:
            return {
                "success": True,
                "ok": True,
                "profile_id": profile_id,
                "database": "biobank_bacterial",
                "dry_run": True,
                "schema_version": "20261207_v2_1",
                "schema_checksum": "sha256:abc123",
                "applied_tables": [],
                "planned_tables": ["strains", "phages"],
                "planned_statements": ["CREATE TABLE IF NOT EXISTS `strains` ..."],
                "explain_checks": [],
                "checked_at": "2026-12-07 22:01:00",
                "error_code": "",
                "error": "",
            }
        return {
            "success": True,
            "ok": True,
            "profile_id": profile_id,
            "database": "biobank_bacterial",
            "dry_run": False,
            "schema_version": "20261207_v2_1",
            "schema_checksum": "sha256:abc123",
            "applied_tables": ["strains", "phages"],
            "planned_tables": [],
            "planned_statements": [],
            "explain_checks": [
                {
                    "name": "strains_pk_lookup",
                    "access_type": "Point_Get",
                    "index_name": "PRIMARY",
                    "passed": True,
                }
            ],
            "checked_at": "2026-12-07 22:02:00",
            "error_code": "",
            "error": "",
        }

    _install_mock_cloud_db_services(
        monkeypatch,
        migrator_attrs={"apply_migrations": _fake_apply},
    )
    client = _make_client()

    # 1. dry_run=True 不触发广播
    resp_dry = client.post(
        "/api/settings/cloud_databases/bacterial/migrate",
        json={"dry_run": True, "run_explain_checks": False},
    )
    assert resp_dry.status_code == 200
    body_dry = resp_dry.json()
    assert body_dry["success"] is True
    assert body_dry["dry_run"] is True
    assert body_dry["planned_tables"] == ["strains", "phages"]
    assert migrate_calls[-1] == ("bacterial", True, False)
    assert broadcast_calls == []

    # 2. dry_run=False 且成功时触发 cloud_db_schema 广播
    resp_apply = client.post(
        "/api/settings/cloud_databases/bacterial/migrate",
        json={"dry_run": False, "run_explain_checks": True},
    )
    assert resp_apply.status_code == 200
    body_apply = resp_apply.json()
    assert body_apply["success"] is True
    assert body_apply["ok"] is True
    assert body_apply["dry_run"] is False
    assert body_apply["explain_checks"][0]["access_type"] == "Point_Get"
    assert migrate_calls[-1] == ("bacterial", False, True)
    assert broadcast_calls == [("data_updated", {"module": "cloud_db_schema"})]

    # 3. 迁移返回失败或抛异常时不广播
    broadcast_calls.clear()

    def _failed_apply(
        profile_id: str,
        *,
        dry_run: bool = False,
        run_explain_checks: bool = True,
    ) -> dict[str, Any]:
        return {
            "success": False,
            "ok": False,
            "profile_id": profile_id,
            "dry_run": dry_run,
            "error_code": "ddl_error",
            "error": "permission denied",
        }

    _install_mock_cloud_db_services(
        monkeypatch,
        migrator_attrs={"apply_migrations": _failed_apply},
    )
    resp_fail = client.post(
        "/api/settings/cloud_databases/bacterial/migrate",
        json={"dry_run": False, "run_explain_checks": True},
    )
    assert resp_fail.status_code == 200
    assert resp_fail.json()["ok"] is False
    assert broadcast_calls == []

    def _raising_apply(
        profile_id: str,
        *,
        dry_run: bool = False,
        run_explain_checks: bool = True,
    ) -> dict[str, Any]:
        raise RuntimeError("migrate_crash")

    _install_mock_cloud_db_services(
        monkeypatch,
        migrator_attrs={"apply_migrations": _raising_apply},
    )
    resp_exc = client.post(
        "/api/settings/cloud_databases/bacterial/migrate",
        json={"dry_run": False, "run_explain_checks": True},
    )
    assert resp_exc.status_code == 200
    assert resp_exc.json() == {"success": False, "ok": False, "error": "migrate_crash"}
    assert broadcast_calls == []


def test_audit_cloud_db_consistency_route(monkeypatch: pytest.MonkeyPatch):
    audit_calls: list[tuple[str, str, str]] = []

    def _fake_audit(
        profile_id: str,
        *,
        bacterial_db: str = "biobank_bacterial",
        viral_db: str = "biobank_viral",
    ) -> dict[str, Any]:
        audit_calls.append((profile_id, bacterial_db, viral_db))
        return {
            "success": True,
            "passed": True,
            "profile_id": profile_id,
            "bacterial_db": bacterial_db,
            "viral_db": viral_db,
            "total_issues": 0,
            "checks": [
                {
                    "check_id": "cross_db_host_link",
                    "label": "宿主菌株关联完整性",
                    "issue_count": 0,
                    "sample_rows": [],
                    "passed": True,
                }
            ],
            "checked_at": "2026-12-07 22:05:00",
            "error_code": "",
            "error": "",
        }

    _install_mock_cloud_db_services(
        monkeypatch,
        audit_attrs={"run_consistency_audit": _fake_audit},
    )
    client = _make_client()

    # 默认参数
    resp_default = client.post("/api/settings/cloud_databases/bacterial/audit", json={})
    assert resp_default.status_code == 200
    body_default = resp_default.json()
    assert body_default["success"] is True
    assert body_default["passed"] is True
    assert body_default["total_issues"] == 0
    assert audit_calls[-1] == ("bacterial", "biobank_bacterial", "biobank_viral")

    # 自定义双库名
    resp_custom = client.post(
        "/api/settings/cloud_databases/viral/audit",
        json={"bacterial_db": "bact_prod", "viral_db": "viral_prod"},
    )
    assert resp_custom.status_code == 200
    assert audit_calls[-1] == ("viral", "bact_prod", "viral_prod")

    # 异常兜底
    def _raising_audit(
        profile_id: str,
        *,
        bacterial_db: str = "biobank_bacterial",
        viral_db: str = "biobank_viral",
    ) -> dict[str, Any]:
        raise ValueError("audit_failed")

    _install_mock_cloud_db_services(
        monkeypatch,
        audit_attrs={"run_consistency_audit": _raising_audit},
    )
    resp_err = client.post("/api/settings/cloud_databases/bacterial/audit", json={})
    assert resp_err.status_code == 200
    assert resp_err.json() == {"success": False, "ok": False, "error": "audit_failed"}
