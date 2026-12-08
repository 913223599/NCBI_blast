# -*- coding: utf-8 -*-
"""设置页云端数据库配置与连通性探测单元测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.backend.routes.settings import router as settings_router
from src.backend.services import cloud_db_config_service as cloud_mod
from src.backend.services.cloud_db_config_service import CloudDbConfigService

pytestmark = pytest.mark.offline


def _make_service(tmp_path: Path) -> CloudDbConfigService:
    return CloudDbConfigService(
        config_path=tmp_path / "config.json",
        secret_store_path=tmp_path / ".cloud_db_secrets.json",
    )


def test_default_profiles_are_empty_and_safe(tmp_path: Path):
    svc = _make_service(tmp_path)
    res = svc.list_profiles()

    assert res["success"] is True
    assert res["driver_name"] == "PyMySQL"
    assert isinstance(res["driver_available"], bool)
    assert res["secret_store_rel"] == "storage/cloud_db/.cloud_db_secrets.json"

    profiles = {item["profile_id"]: item for item in res["profiles"]}
    assert set(profiles.keys()) == {"viral", "bacterial", "auth"}

    for pid, expected_db in (
        ("viral", "biobank_viral"),
        ("bacterial", "biobank_bacterial"),
        ("auth", "biobank_auth"),
    ):
        item = profiles[pid]
        assert item["enabled"] is False
        assert item["provider"] == "tidb_cloud"
        assert item["host"] == ""
        assert item["port"] == 4000
        assert item["database"] == ""
        assert item["suggested_database"] == expected_db
        assert item["username"] == ""
        assert item["has_password"] is False
        assert item["password_masked"] == ""
        assert "password" not in item
        assert item["ssl_mode"] == "verify_identity"
        assert item["connect_timeout_sec"] == 15
        assert item["read_timeout_sec"] == 30
        assert item["write_timeout_sec"] == 30
        assert item["pool_size"] == 3
        assert item["max_overflow"] == 5
        assert item["pool_recycle_sec"] == 270
        assert item["pool_pre_ping"] is True
        assert item["retry_count"] == 3


def test_save_profile_isolates_password_and_preserves_when_blank(tmp_path: Path):
    svc = _make_service(tmp_path)
    secret_value = "Secret#123456"

    saved = svc.save_profile(
        "viral",
        {
            "enabled": True,
            "provider": "tidb_cloud",
            "host": "db-viral.example.invalid",
            "port": 4000,
            "database": "biobank_viral",
            "username": "viral_app",
            "password": secret_value,
            "ssl_mode": "verify_identity",
            "pool_size": 4,
            "note": "viral cluster",
        },
    )

    assert saved["success"] is True
    profile = saved["profile"]
    assert profile["enabled"] is True
    assert profile["host"] == "db-viral.example.invalid"
    assert profile["database"] == "biobank_viral"
    assert profile["has_password"] is True
    assert profile["password_masked"] == "Se*********56"
    assert "password" not in profile

    # 普通配置文件中绝不能出现明文密码
    config_raw = (tmp_path / "config.json").read_text(encoding="utf-8")
    assert secret_value not in config_raw
    config_json = json.loads(config_raw)
    assert config_json["cloud_databases"]["viral"]["host"] == "db-viral.example.invalid"

    # 独立密钥文件存储明文密码
    secrets_raw = (tmp_path / ".cloud_db_secrets.json").read_text(encoding="utf-8")
    assert secret_value in secrets_raw

    # 修改参数但留空密码，应保留原有密码
    updated = svc.save_profile(
        "viral",
        {
            "enabled": True,
            "host": "db-viral-2.example.invalid",
            "port": 4000,
            "database": "biobank_viral",
            "username": "viral_app",
            "password": "",
            "clear_password": False,
        },
    )
    assert updated["profile"]["has_password"] is True
    assert updated["profile"]["password_masked"] == "Se*********56"
    assert updated["profile"]["host"] == "db-viral-2.example.invalid"

    # 传 clear_password=True 清空密码
    cleared = svc.save_profile(
        "viral",
        {
            "host": "db-viral-2.example.invalid",
            "clear_password": True,
        },
    )
    assert cleared["profile"]["has_password"] is False
    assert cleared["profile"]["password_masked"] == ""

    # 再次写入密码后测试 clear_password() 方法
    svc.save_profile("bacterial", {"password": "Bact#9999"})
    cleared_bact = svc.clear_password("bacterial")
    assert cleared_bact["success"] is True
    assert cleared_bact["profile"]["has_password"] is False


def test_validation_and_bounds_clamping(tmp_path: Path):
    svc = _make_service(tmp_path)

    with pytest.raises(ValueError, match="profile_id"):
        svc.save_profile("unknown", {"host": "db.example.invalid"})

    with pytest.raises(ValueError, match="provider"):
        svc.save_profile("viral", {"provider": "postgres"})

    with pytest.raises(ValueError, match="ssl_mode"):
        svc.save_profile("viral", {"ssl_mode": "invalid_ssl"})

    with pytest.raises(ValueError, match="port"):
        svc.save_profile("viral", {"port": 70000})

    res = svc.save_profile(
        "bacterial",
        {
            "connect_timeout_sec": 999,
            "read_timeout_sec": 1,
            "write_timeout_sec": 1000,
            "pool_size": 99,
            "max_overflow": -5,
            "pool_recycle_sec": 10,
            "retry_count": 50,
        },
    )
    prof = res["profile"]
    assert prof["connect_timeout_sec"] == 120
    assert prof["read_timeout_sec"] == 5
    assert prof["write_timeout_sec"] == 300
    assert prof["pool_size"] == 20
    assert prof["max_overflow"] == 0
    assert prof["pool_recycle_sec"] == 60
    assert prof["retry_count"] == 10


def test_connection_probe_success_and_sys_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc = _make_service(tmp_path)
    svc.save_profile(
        "viral",
        {
            "enabled": True,
            "provider": "tidb_cloud",
            "host": "gateway.example.invalid",
            "port": 4000,
            "database": "sys",
            "username": "viral_user",
            "password": "TestPassWord99",
            "ssl_mode": "verify_identity",
        },
    )

    captured_kwargs: dict[str, Any] = {}

    class _FakeCursor:
        def __init__(self) -> None:
            self._last: tuple[Any, ...] | None = None

        def __enter__(self) -> "_FakeCursor":
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

        def execute(self, sql: str, args: Any = None) -> None:
            normalized = sql.strip().upper()
            if normalized.startswith("SELECT VERSION()"):
                self._last = ("8.0.11-TiDB-v8.5.3-serverless", "viral_user@%", "sys")
            elif normalized.startswith("SHOW STATUS") and args == ("Ssl_version",):
                self._last = ("Ssl_version", "TLSv1.3")
            elif normalized.startswith("SHOW STATUS") and args == ("Ssl_cipher",):
                self._last = ("Ssl_cipher", "TLS_AES_128_GCM_SHA256")
            elif normalized.startswith("SHOW VARIABLES") and args == ("wait_timeout",):
                self._last = ("wait_timeout", "28800")
            elif normalized == "SELECT 1":
                self._last = (1,)
            else:
                self._last = None

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._last

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

        def close(self) -> None:
            return None

    fake_pymysql = types.SimpleNamespace(
        connect=lambda **kwargs: (captured_kwargs.update(kwargs), _FakeConn())[1]
    )
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)
    monkeypatch.setattr(
        cloud_mod.socket,
        "getaddrinfo",
        lambda host, port, type=0: [(2, 1, 6, "", ("8.222.144.67", port))],
    )

    result = svc.test_connection("viral")
    assert result["success"] is True
    assert result["ok"] is True
    assert result["server_version"] == "8.0.11-TiDB-v8.5.3-serverless"
    assert result["current_user"] == "viral_user@%"
    assert result["current_database"] == "sys"
    assert result["ssl_version"] == "TLSv1.3"
    assert result["ssl_cipher"] == "TLS_AES_128_GCM_SHA256"
    assert result["wait_timeout"] == "28800"
    assert result["resolved_ips"] == ["8.222.144.67"]
    assert result["is_fake_ip"] is False
    assert "biobank_viral" in result["warning"]
    assert captured_kwargs["ssl_verify_cert"] is True
    assert captured_kwargs["ssl_verify_identity"] is True
    assert captured_kwargs["user"] == "viral_user"
    assert captured_kwargs["password"] == "TestPassWord99"

    # last_test 应持久化写回配置
    listed = svc.list_profiles()
    viral_prof = next(item for item in listed["profiles"] if item["profile_id"] == "viral")
    assert viral_prof["last_test"]["ok"] is True
    assert viral_prof["last_test"]["ssl_version"] == "TLSv1.3"


def test_connection_probe_gracefully_degrades_when_driver_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    svc = _make_service(tmp_path)
    svc.save_profile(
        "bacterial",
        {
            "host": "gateway.example.invalid",
            "port": 4000,
            "database": "biobank_bacterial",
            "username": "bact_user",
            "password": "TestPassWord88",
        },
    )

    orig_find_spec = importlib.util.find_spec

    def _fake_find_spec(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "pymysql":
            return None
        return orig_find_spec(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "pymysql", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec", _fake_find_spec)

    res = svc.test_connection("bacterial")
    assert res["success"] is False
    assert res["ok"] is False
    assert res["error_code"] == "driver_missing"


def test_settings_cloud_db_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc = _make_service(tmp_path)
    monkeypatch.setattr(cloud_mod, "get_cloud_db_config_service", lambda: svc)

    app = FastAPI()
    app.include_router(settings_router)
    client = TestClient(app)

    resp_list = client.get("/api/settings/cloud_databases")
    assert resp_list.status_code == 200
    body_list = resp_list.json()
    assert body_list["success"] is True
    assert len(body_list["profiles"]) == 3
    profile_ids = [item["profile_id"] for item in body_list["profiles"]]
    assert profile_ids == ["viral", "bacterial", "auth"]

    resp_save = client.post(
        "/api/settings/cloud_databases/viral",
        json={
            "enabled": True,
            "host": "route.example.invalid",
            "port": 4000,
            "database": "biobank_viral",
            "username": "u_viral",
            "password": "RoutePassword1",
        },
    )
    assert resp_save.status_code == 200
    assert resp_save.json()["success"] is True
    assert resp_save.json()["profile"]["has_password"] is True

    monkeypatch.setattr(
        svc,
        "test_connection",
        lambda profile_id, override_payload=None: {
            "success": True,
            "ok": True,
            "profile_id": profile_id,
            "connect_ms": 120.5,
            "query_ms": 215.2,
            "server_version": "8.0.11-TiDB-v8.5.3-serverless",
            "ssl_version": "TLSv1.3",
            "ssl_cipher": "TLS_AES_128_GCM_SHA256",
            "resolved_ips": ["8.222.144.67"],
            "is_fake_ip": False,
            "tested_at": "2026-12-07 21:30:00",
        },
    )
    resp_test = client.post(
        "/api/settings/cloud_databases/viral/test",
        json={"host": "route.example.invalid"},
    )
    assert resp_test.status_code == 200
    assert resp_test.json()["ok"] is True
    assert resp_test.json()["connect_ms"] == 120.5

    resp_del = client.delete("/api/settings/cloud_databases/viral/secret")
    assert resp_del.status_code == 200
    assert resp_del.json()["success"] is True
    assert resp_del.json()["profile"]["has_password"] is False
